// The Clusters tab (#15, #21, #26) on the API: the mockup's clustersView() (mockups/portal/Main.dc.html), built from the calls its
// footnotes name. MOCKUP-CONTRACT.md, "Where the portal's Clusters and Access tabs differ from the mockup", lists what differs.
//
// The workflow, step by step:
//   1. GET /api/v1/clusters lists every cluster (clusters:read). Each row's Delivery is its GET .../sync's mode (#968). The open
//      cluster is the address's `cluster`, else the first; Open on a row opens another.
//   2. The open cluster: GET /api/v1/clusters/{id} and .../health (clusters:read), .../sync (objects:read), .../capacity and
//      .../capacity/history from today's first hour (capacity:read), .../namespaces?q=&limit=10 (objects:read), and the adoption
//      candidates and skipped namespaces (namespaces:write). Each card asks only what the person's roles grant in the cluster's
//      environment (/me access.roles, decision 24); otherwise it says which permission is missing, in the API's words.
//   3. Probe now (operations:run) and Run snapshot now (operations:run) confirm in their card, then send one call each: no dry run,
//      no key, as the API takes them. Scan for adoption (adoption:write) checks first (dryRun=true, every candidate), then Open
//      adoption requests sends the candidates whose plan passed, with the Justification and one Idempotency-Key per scan.
//   4. A panel takes the focus when it opens, its answer takes it when it comes, and Close or Cancel gives it back to the
//      button that opened the panel (WAI-ARIA APG, Dialog pattern).
import { useEffect, useRef, useState } from "react";
import { useClusters, useMe, useNamespaceList, useAdoptionList } from "../api/hooks";
import type { Me } from "../api/hooks";
import { useCluster, useClusterCapacity, useClusterHealth, useClusterHistory, useClusterModes, useClusterSync, useProbe, useRunSnapshot, useScan } from "../api/hooks/clusters";
import type { AdoptionScanView, Answer, ClusterSnapshot, ClusterSync, ClusterView } from "../api/hooks/clusters";
import { ClustersView } from "../components/clusters/ClustersView";
import type { ClustersVM } from "../components/clusters/ClustersView";
import { cells, pill } from "../components/clusters/parts";
import type { PanelView, RowView } from "../components/clusters/parts";
import { Callout, focusAfter, focusBack } from "../components/ui";
import { grantsIn } from "./access";
import { blockedOf, J, keyFor, minuteOf, NO_ENVIRONMENT, offerOf, pct, problemText, refusalOf, unnamedOffer, unnamedRefusal, whenOf } from "./clustersParts";
import { isoDay } from "./format";
import { MARK } from "./plan";
import type { TabProps } from "./route";

const CL_TONE: Record<string, string> = { connected: "ok", unreachable: "bad", "not-imported": "", "invalid-secret": "bad", "cert-verify-failed": "bad", auth_failed: "bad" };
const GIB = 2 ** 30;
const cores = (m: number | null | undefined): string => (m == null ? "—" : `${Math.round(m / 1000)} cores`);
const gib = (b: number | null | undefined): string => (b == null ? "—" : `${Math.round(b / GIB)} Gi`);
const NS_LIMIT = 10;
const TYPE_MS = 300;

/** The one open confirmation of the tab: which, for which cluster, and its fields. `n` counts the openings. */
type Act = { where: "probe" | "snap" | "scan"; id: string; n: number; why: string };

const EMPTY_PANEL: PanelView = {
  show: false, tone: "", title: "", lede: "", rows: [], fields: [], asking: false, hasCheck: false, check: () => undefined, hasNote: false, noteTone: "", noteTitle: "",
  noteText: "", hasList: false, list: [], hasBody: false, body: "", hasAlt: false, alt: () => undefined, altLabel: "", confirmCls: "primary", locked: false,
  confirm: () => undefined, confirmLabel: "", keep: () => undefined, keepLabel: "", status: "", done: false, resultTone: "", resultTitle: "", resultText: "",
  resultBody: "", flip: () => undefined, flipLabel: ""
};

/** The answer of a send, as the panel shows it once it is done: the 2xx or the API's refusal. A lost answer keeps the question. */
function doneOf<T>(answer: Answer<T>, ok: (data: T, status: number) => { title: string; text: string; body: string }): Partial<PanelView> | null {
  if (answer.state === "ok") return { done: true, asking: false, resultTone: "ok", ...(({ title, text, body }) => ({ resultTitle: title, resultText: text, resultBody: body }))(ok(answer.data, answer.status)) };
  if (answer.state === "refused") {
    return { done: true, asking: false, resultTone: "bad", resultTitle: `${answer.status} ${answer.code} · not sent`, resultText: `${answer.detail}.`.replace(/\.\.$/, "."), resultBody: problemText(answer.status, answer.problem) };
  }
  return null;
}

const LOST = { hasNote: true, noteTone: "bad", noteTitle: "No answer", noteText: "The API did not answer, so whether the call was done is not known. The same call can be sent again." };

/** The words of a plan of one candidate (the mockup's plan list): planned with its findings and approval, or refused. */
function scanItem(i: AdoptionScanView["items"][number]) {
  if (i.outcome === "refused" || !i.approval) return { s: "fail", mark: MARK.fail, l: i.namespace, n: i.problem ? `${i.problem.code}: ${i.problem.detail}` : "refused" };
  const need = i.approval.slots.reduce((n, x) => n + x.count, 0);
  const groups = [...new Set(i.approval.slots.map((x) => x.group))].join(" + ");
  const why = i.approval.slots.map((x) => x.reason).join("; ");
  return { s: "pass", mark: MARK.pass, l: i.namespace, n: `planned under tier custom · ${i.findings ?? 0} findings · ${i.approval.rule}: ${need ? `${need} from ${groups}${why ? ` (${why})` : ""}` : "no approval needed"}` };
}

export function ClustersTab({ config, params, setParams, open }: TabProps) {
  const me = useMe();
  if (me.state !== "ok") return blockedOf(me, { loading: "Loading your access…", forbidden: "You do not have permission to see the clusters.", error: "Your access did not load." });
  return <Clusters me={me.data} instLabel={config.instance} params={params} setParams={setParams} open={open} />;
}

function Clusters({ me, instLabel, params, setParams, open }: { me: Me; instLabel: string } & Pick<TabProps, "params" | "setParams" | "open">) {
  const list = useClusters();
  const items: ClusterView[] = list.state === "ok" ? list.data.items : [];
  const sel = items.find((c) => c.clusterId === params.get("cluster")) ?? items[0];
  const id = sel?.clusterId ?? "";
  const env = sel?.environment ?? "";
  const can = (permission: string) => !!sel && grantsIn(me.access, permission, env);
  // A cluster that clusters.yaml does not name has no environment: its capacity and adoption routes answer nobody (clustersParts).
  const named = env !== "";
  const canCap = named && can("capacity:read");
  // The mode of each cluster whose sync the person may read (objects:read in its environment); the others show "—".
  const modes = useClusterModes(items.filter((c) => grantsIn(me.access, "objects:read", c.environment)).map((c) => c.clusterId), true);

  const one = useCluster(id);
  const health = useClusterHealth(id);
  const sync = useClusterSync(id, can("objects:read"));
  const cap = useClusterCapacity(id, canCap);
  const [today] = useState(() => `${isoDay(new Date())}T00:00:00Z`);
  const history = useClusterHistory(id, today, canCap);
  const [typed, setTyped] = useState("");
  const [q, setQ] = useState("");
  useEffect(() => {
    const t = setTimeout(() => setQ(typed.trim()), TYPE_MS);
    return () => clearTimeout(t);
  }, [typed]);
  const nsQuery = { ...(q ? { q } : {}), limit: NS_LIMIT };
  const ns = useNamespaceList(id, nsQuery, can("objects:read"));
  const canAdopt = named && can("namespaces:write");
  const candidates = useAdoptionList(id, "candidates", canAdopt);
  const skipped = useAdoptionList(id, "skipped", canAdopt);

  const [act, setAct] = useState<Act | null>(null);
  const probe = useProbe();
  const snapshot = useRunSnapshot();
  const check = useScan();
  const scan = useScan();
  const scanKey = useRef<{ key: string; write: string } | null>(null);
  const noteRef = useRef<HTMLDivElement>(null);
  const openings = useRef(0);

  // An answer takes the focus, so it is read before the rest of the card (the skill's success state; WCAG 2.2, 2.4.3).
  const answered = [probe.answer.state, snapshot.answer.state, check.answer.state, scan.answer.state].join();
  useEffect(() => {
    if (act && /ok|refused|lost/.test(answered)) noteRef.current?.focus();
  }, [answered]);

  // A write in flight keeps its confirmation and its cluster until it is answered. Closing it, or opening another, would drop
  // the answer (reset) while useOneAtATime still held the call: the next press sent nothing and showed nothing.
  const inFlight = [probe, snapshot, check, scan].some((w) => w.answer.state === "sending");
  const OPENER = { probe: ["cl-health", "Probe now"], snap: ["cl-cap", "Run snapshot now"], scan: ["cl-adopt", "Scan for adoption"] } as const;
  const start = (where: Act["where"]) => {
    if (inFlight) return;
    for (const w of [probe, snapshot, check, scan]) w.reset();
    focusAfter(() => setAct({ where, id, n: ++openings.current, why: "" }), where === "scan" ? `cl-${where}-why-text` : `cl-${where}`);
  };
  const close = () => {
    if (inFlight) return;
    const where = act?.where;
    focusBack(() => setAct(null), () => (where ? [...document.querySelectorAll<HTMLElement>(`#${OPENER[where][0]} button`)].find((b) => b.textContent?.trim() === OPENER[where][1]) : null), where ? OPENER[where][0] : "cl-health");
  };
  const pick = (c: ClusterView) => {
    if (inFlight) return;
    setAct(null);
    setTyped("");
    setQ("");
    setParams({ cluster: c.clusterId });
  };

  // ---------- the list
  const attention = items.filter((c) => c.status !== "connected" || c.findings.length || !c.writes).length;
  const rows: RowView[] = items.map((c) => {
    const on = c === sel;
    return { cls: on ? "sel" : "", cells: cells([c.clusterId, c.environment, pill(c.status + (c.status !== "connected" ? ` since ${minuteOf(c.statusSince)}` : ""), CL_TONE[c.status] ?? ""),
      c.writes ? "yes" : pill("no", "warn"), modes.get(c.clusterId) ?? "—", c.serverVersion, whenOf(c.tokenExpiresAt), String(c.findings.length),
      { t: on ? "Selected" : "Open", btn: true, aria: `${on ? "Selected: " : "Open "}${c.clusterId}`, pick: () => pick(c) }]) };
  });

  // ---------- import and health
  const v = one.state === "ok" ? one.data : sel;
  const h = health.state === "ok" ? health.data : null;
  const info = v ? [
    { k: "Status", v: `${v.status} since ${whenOf(v.statusSince)}` },
    { k: "Import", v: `Secret cmapi-imports/${v.secretName ?? "—"} · TLS ${v.trust?.source ?? "—"}` },
    { k: "Token expires", v: `${whenOf(v.tokenExpiresAt)} (the baseline rewrites it at 80% of its life)` },
    { k: "Server", v: v.serverVersion || "—" },
    { k: "Writes", v: v.writes ? `yes · ${v.gitopsPath}` : "no: reads only, until clusters.yaml names it" },
    { k: "Labels", v: Object.entries(v.labels as Record<string, string>).map(([k, x]) => `${k} ${x}`).join(" · ") || "none" },
    { k: "Last probe", v: whenOf(v.lastProbeAt) }
  ] : [];
  const n = h?.nodes;
  const nodes = n && n.total != null ? `${n.total} nodes · ${n.notReady ?? 0} not ready · ${n.cordoned ?? 0} cordoned · ${n.tainted ?? 0} tainted` : `unknown: ${n?.detail ?? "the cluster did not answer"}`;
  const watches = (h?.watches ?? []).map((w) => ({ cells: cells([w.kind, pill(w.state, w.state === "ok" ? "ok" : "bad"), w.cacheAgeSeconds == null ? "—" : `${w.cacheAgeSeconds} s`, w.detail || "—"]) }));
  const status = v?.status ?? "";

  // ---------- delivery
  const unreachable = sync.state === "error" && sync.code === "cluster-unreachable";
  const syncVm = ((): ClustersVM["sync"] => {
    if (unreachable) {
      return { mode: "—", state: "503 cluster-unreachable", tone: "bad", detail: `The API answers 503 cluster-unreachable: ${sync.cause}. No Application is listed as if there were none.`, hasDetail: true, hasApps: false, apps: [], message: "", hasMessage: false };
    }
    const s: ClusterSync | null = sync.state === "ok" ? sync.data : null;
    if (!s) return { mode: "—", state: "", tone: "", detail: "", hasDetail: false, hasApps: false, apps: [], message: "", hasMessage: false };
    const apps = s.applications;
    const off = apps.find((x) => x.sync !== "Synced");
    return { mode: s.mode, state: s.state, tone: s.state === "read" ? (off || !apps.length ? "warn" : "ok") : "", detail: s.detail ?? "", hasDetail: !!s.detail, hasApps: apps.length > 0,
      apps: apps.map((x) => ({ cells: cells([x.name, x.namespace, pill(x.state, x.state === "found" ? "ok" : "warn"), pill(x.sync ?? "—", x.sync === "Synced" ? "ok" : "warn"),
        pill(x.health ?? "—", x.health === "Healthy" ? "ok" : "bad"), x.revision, x.operationPhase]) })),
      message: off && apps[0] === off ? `${off.operationMessage ?? off.detail ?? ""} · out of sync: ${off.outOfSync.map((r) => `${r.kind} ${r.namespace ? `${r.namespace}/` : ""}${r.name}`).join(", ") || "none"}` : "",
      hasMessage: !!off && apps[0] === off };
  })();

  // ---------- capacity
  const snap: ClusterSnapshot | null = cap.state === "ok" ? cap.data : null;
  const fresh = snap?.snapshot.state === "ok";
  const intervals = snap ? snap.staleAfterSeconds / snap.intervalSeconds : 2;
  const staleText = !snap ? "" : snap.snapshot.state === "stale" && snap.snapshot.takenAt
    ? `${id}'s newest complete snapshot is from ${minuteOf(snap.snapshot.takenAt)}, older than ${intervals === 2 ? "two" : intervals} intervals: placement leaves it out until a fresh one is complete.`
    : `${id}: ${snap.snapshot.detail ?? snap.snapshot.state}; placement leaves it out until a fresh one is complete.`;
  const points = history.state === "ok" ? history.data.points.filter((p) => p.at >= today).map((p) => ({ cells: cells([`${p.at.slice(11, 13)}:00`, pct(p.cpu?.commitment), pct(p.memory?.commitment), `${p.samples} of ${p.expected}`]) })) : [];
  const capVm: ClustersVM["cap"] = {
    stale: !!snap && !fresh, fresh: !!snap && fresh,
    pill: !snap ? "" : fresh ? `snapshot ${minuteOf(snap.snapshot.takenAt)} · complete` : snap.snapshot.takenAt ? `stale since ${minuteOf(snap.snapshot.takenAt)}` : "no snapshot yet",
    tone: fresh ? "ok" : "bad",
    rows: (snap?.scopes ?? []).map((s) => ({ cells: cells([s.scope.replace(":", " "), cores(s.cpu.allocatable), cores(s.cpu.quotaCommitted), cores(s.cpu.usedPeak), gib(s.memory.allocatable), gib(s.memory.quotaCommitted), gib(s.memory.usedPeak)]) })),
    points, staleText
  };

  // ---------- namespaces
  const nsPage = ns.state === "ok" ? ns.data : null;
  const nsRows = (nsPage?.items ?? []).map((x) => {
    const held = x.sync.openRequest?.requestId ?? x.openRequest;
    return { cells: cells([x.name, x.team, x.tier, held ? pill(`pending ${held}`, "warn") : pill("unknown"), held ?? "—",
      { t: "Open in Quotas", btn: true, aria: `Open in Quotas: ${x.name}`, pick: () => open("quotas", { ns: `${id}/${x.name}` }) }]) };
  });

  // ---------- adoption
  const cand = candidates.state === "ok" ? candidates.data.items : [];
  const skip = skipped.state === "ok" ? skipped.data.items : [];
  const scanOffer = named ? offerOf(me, "adoption:write", env, id, "Scanning for adoption") : unnamedOffer(id, "Scanning for adoption", false);

  // ---------- the open confirmation
  const panel = ((): PanelView => {
    if (!act || act.id !== id) return EMPTY_PANEL;
    const base: PanelView = { ...EMPTY_PANEL, show: true, asking: true, keep: close, confirmCls: "primary" };
    if (act.where === "probe") {
      const p: PanelView = { ...base, title: `Probe ${id} now?`, lede: `cmapi runs the relist checks on ${id}'s import Secret with the credential it holds, and answers with the cluster's diagnostics. No Secret and no cluster resource changes.`,
        rows: [{ k: "Call", v: `POST /api/v1/clusters/${id}:probe` }, { k: "Permission", v: `operations:run in ${env}` }], confirmLabel: "Probe", keepLabel: "Not now",
        sending: probe.answer.state === "sending", busy: probe.answer.state === "sending" ? "Sending…" : "", confirm: () => probe.run(id),
        ...(probe.answer.state === "lost" ? LOST : {}) };
      return { ...p, ...doneOf(probe.answer, (c: ClusterView) => ({
        title: `200 OK · ${id} · ${c.status}`,
        text: c.status === "connected" ? "The checks passed; the diagnostics above are current." : `${id} is still ${c.status}: ${c.findings[0] ?? "no finding"}. Its reads stay paused; every other cluster is read as before.`,
        body: `HTTP 200 · application/json (excerpt)\n${J({ clusterId: c.clusterId, status: c.status, checkedAt: c.checkedAt, lastProbeAt: c.lastProbeAt, serverVersion: c.serverVersion, findings: c.findings })}` })) };
    }
    if (act.where === "snap") {
      const p: PanelView = { ...base, title: `Take a capacity snapshot of ${id} now?`, lede: "The worker takes the snapshot outside its 30-minute interval: one read of the cluster's nodes and quotas, and one of its Thanos for the usage. Placement uses it as soon as it is complete.",
        rows: [{ k: "Call", v: `POST /api/v1/clusters/${id}/capacity/snapshots:run` }, { k: "Permission", v: `operations:run in ${env}` }], confirmLabel: "Run snapshot now", keepLabel: "Not now",
        sending: snapshot.answer.state === "sending", busy: snapshot.answer.state === "sending" ? "Sending…" : "", confirm: () => snapshot.run(id),
        ...(snapshot.answer.state === "lost" ? LOST : {}) };
      return { ...p, ...doneOf(snapshot.answer, (r: { clusterId: string; queued: boolean }, code) => ({
        title: r.queued ? `${code} Accepted · queued` : `${code} Accepted · already queued`,
        text: r.queued ? "The snapshot runs on the worker's next pass; its row appears above when it is complete." : `A snapshot of ${id} already waits for the worker; its row appears above when it is complete.`,
        body: `HTTP ${code} · application/json (excerpt)\n${J(r)}` })) };
    }
    // The adoption scan: Check (dry run) plans every candidate; Open adoption requests sends those whose plan passed.
    const why = act.why;
    const c = check.answer, s = scan.answer;
    const plan = c.state === "ok" ? c.data : null;
    const planned = plan ? plan.items.filter((i) => i.outcome === "planned").map((i) => i.namespace) : [];
    const todo = why.trim() ? [] : ["Justification: say why these namespaces come under cmapi."];
    const passed = !!plan && planned.length > 0;
    const blocked = !passed || todo.length > 0;
    const p: PanelView = { ...base, title: `Scan ${id} for adoption`, lede: "Check (dry run) plans the adoption of each candidate as one adoption would, and opens nothing. Open adoption requests then opens one ordinary request for each plan that passes; each waits for its approvals.",
      rows: [{ k: "Call", v: `POST /api/v1/clusters/${id}/adoption:scan (dryRun=true by default; dryRun=false opens the requests)` }, { k: "Permission", v: `adoption:write in ${env}, an admin operation; one adoption alone is :adopt (namespaces:write)` }],
      fields: [{ id: "cl-scan-why-text", hintId: "cl-scan-why-text-hint", label: "Justification (required to open the requests)", hint: "Recorded on each request it opens, for example why these namespaces come under cmapi now.",
        value: why, isText: false, isArea: true, isDate: false, onChange: (e) => setAct({ ...act, why: e.target.value }) }],
      hasCheck: true, confirmLabel: "Open adoption requests", keepLabel: "Cancel", locked: blocked, sending: s.state === "sending",
      check: () => { if (s.state !== "sending") check.run({ clusterId: id, dryRun: true }); },
      // isAriaDisabled swallows a press while it is off; the status line under it says what is missing.
      confirm: () => {
        if (blocked) return;
        const write = { clusterId: id, namespaces: planned, justification: why.trim() };
        scan.run({ ...write, dryRun: false, key: keyFor(scanKey, J(write)) });
      },
      busy: c.state === "sending" ? "Checking…" : s.state === "sending" ? "Sending…" : "",
      status: c.state === "idle" ? "Press Check (dry run) first: Open adoption requests stays off until a check passes."
        : !passed ? "The check did not pass: change the form and check again."
        : todo.length ? `Before Open adoption requests: ${todo.join(" ")}` : "The check passed. Open adoption requests sends this plan." };
    if (s.state === "lost") Object.assign(p, LOST);
    else if (c.state === "refused") {
      Object.assign(p, { hasNote: true, noteTone: "bad", noteTitle: `The check failed: ${c.status} ${c.code} · nothing written`, noteText: `No request was stored and nothing was written to Git. ${c.detail}.`,
        hasBody: true, body: problemText(c.status, c.problem) });
    } else if (c.state === "lost") Object.assign(p, LOST);
    else if (plan) {
      const rest = plan.notScanned.length ? ` Not scanned in this call (at most 25): ${plan.notScanned.join(", ")}.` : "";
      Object.assign(p, { hasNote: true, noteTone: planned.length ? "info" : "warn",
        noteTitle: `The check passed (dry run, 200). ${planned.length} of ${plan.candidates} candidates planned; nothing opened.`,
        noteText: `A refused plan is listed with its problem, and the others go on.${rest}`, hasList: plan.items.length > 0, list: plan.items.map(scanItem),
        hasBody: true, body: `HTTP 200 · application/json (excerpt)\n${J({ clusterId: plan.clusterId, dryRun: plan.dryRun, candidates: plan.candidates, notScanned: plan.notScanned,
          items: plan.items.map((i) => ({ namespace: i.namespace, outcome: i.outcome, findings: i.findings, requestId: i.requestId, problem: i.problem })) })}` });
    }
    return { ...p, ...doneOf(s, (r: AdoptionScanView, code) => {
      const opened = r.items.filter((i) => i.requestId);
      const waiting = opened.every((i) => i.status === "pending_approval");
      return { title: `${code} Accepted · adoption requests opened`,
        text: waiting ? "Each planned candidate is now an ordinary adoption request in pending_approval, under the adoption approval rules. The scan is audited."
          : `Each planned candidate is now an ordinary adoption request, under the adoption approval rules: ${opened.map((i) => `${i.namespace} ${i.requestId} (${i.status})`).join(", ")}. The scan is audited.`,
        body: `HTTP ${code} · application/json (excerpt)\n${J({ clusterId: r.clusterId, dryRun: r.dryRun, items: r.items.map((i) => ({ namespace: i.namespace, outcome: i.outcome, requestId: i.requestId, status: i.status, problem: i.problem })) })}` };
    }) };
  })();

  const cl: ClustersVM = {
    head: `${items.length} clusters · ${attention} need attention`, rows, sel: id, title: `${id} · ${env}`, info,
    findings: (v?.findings ?? []).map((t) => ({ t })), hasFindings: !!v?.findings.length, nodes, watches,
    healthPill: h?.healthy ? "healthy" : status === "connected" ? "watch" : status, healthTone: h?.healthy ? "ok" : status === "connected" ? "warn" : "bad",
    probe: offerOf(me, "operations:run", env, id, "Probe", true), probeStart: () => start("probe"),
    sync: syncVm, cap: capVm, snap: offerOf(me, "operations:run", env, id, "Run snapshot now", true), snapStart: () => start("snap"),
    ns: { q: typed, onType: (e) => setTyped(e.target.value), rows: nsRows, none: !!nsPage && !nsRows.length,
      range: nsPage?.total ? `1–${Math.min(NS_LIMIT, nsPage.items.length)} of ${nsPage.total}` : "0 namespaces",
      call: `GET /api/v1/clusters/${id}/namespaces?${q ? `q=${encodeURIComponent(q)}&` : ""}limit=${NS_LIMIT}` },
    adopt: {
      count: canAdopt ? `${cand.length} candidate${cand.length === 1 ? "" : "s"} · ${skip.length} skipped by a rule` : "not shown",
      forbidden: !canAdopt, forbiddenText: named ? `The candidates and the skipped namespaces need namespaces:write in ${env}. The API answers ${refusalOf(me, "namespaces:write", env, id)}.`
        : `The candidates and the skipped namespaces: ${NO_ENVIRONMENT(id)}. The API answers ${unnamedRefusal(id, false)}.`,
      candidates: cand.map((x) => ({ cells: cells([x.name, (x.missingKeys ?? []).filter((m) => m.required).map((m) => m.key).join(", ") || "none", x.recognised.join(", ") || "none"]) })),
      none: canAdopt && candidates.state === "ok" && !cand.length, some: canAdopt && cand.length > 0,
      skipped: skip.map((x) => ({ k: x.name, v: x.rule ? `${x.rule}: ${x.detail}` : x.detail })), hasSkipped: canAdopt && skip.length > 0,
      scan: scanOffer, canScan: scanOffer.offered && cand.length > 0, scanStart: () => start("scan")
    },
    at: { probe: act?.where === "probe", snap: act?.where === "snap", scan: act?.where === "scan" }, panel
  };

  // `hidden`: the route answers 404 cluster-not-found outside the caller's environments, as for an unknown cluster (capacity).
  const lacks = (permission: string, what: string, hidden = false) => (
    <Callout tone="info" title={`Not shown: ${permission} is not granted`}>{`${what} need${what.endsWith("s") ? "" : "s"} ${permission} in ${env}. The API answers ${refusalOf(me, permission, env, id, hidden)}.`}</Callout>
  );
  const listBlocked = blockedOf(list, { loading: "Loading clusters…", forbidden: "You do not have permission to see the clusters.", error: "The clusters did not load." });
  return (
    <ClustersView cl={cl} instLabel={instLabel} portal={{
      list: listBlocked,
      detail: listBlocked || !sel ? (listBlocked ? <></> : <Callout tone="info" title="No cluster is known to this instance." />) : undefined,
      health: blockedOf(one.state === "ok" ? health : one, { loading: "Loading the cluster…", forbidden: "You do not have permission to see this cluster.", error: "The cluster did not load." }),
      sync: !can("objects:read") ? lacks("objects:read", "The delivery") : unreachable ? undefined
        : blockedOf(sync, { loading: "Loading the delivery…", forbidden: "You do not have permission to see the delivery.", error: "The delivery did not load." }),
      cap: !named ? <Callout tone="info" title="Not shown: the cluster has no environment">{`The snapshot: ${NO_ENVIRONMENT(id)}. The API answers ${unnamedRefusal(id, true)}.`}</Callout>
        : !canCap ? lacks("capacity:read", "The snapshot", true)
        : blockedOf(cap.state === "ok" ? history : cap, { loading: "Loading the snapshot…", forbidden: "You do not have permission to see the snapshot.", error: "The snapshot did not load." }),
      ns: !can("objects:read") ? lacks("objects:read", "The namespaces")
        : blockedOf(ns, { loading: "Loading the namespaces…", forbidden: "You do not have permission to see the namespaces.", error: "The namespaces did not load." }),
      adopt: !canAdopt ? undefined
        : blockedOf(candidates.state === "ok" ? skipped : candidates, { loading: "Loading the candidates…", forbidden: "You do not have permission to see the candidates.", error: "The candidates did not load." }),
      nsBusy: ns.state === "ok" && ns.refreshing,
      noteRef
    }} />
  );
}
