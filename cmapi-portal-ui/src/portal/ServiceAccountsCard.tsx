// The Quotas detail's Service accounts card (stories #23 and #24) on the API: a namespace's ServiceAccounts with their role
// and SCC grants (one call, the owner's D1), and each action of the mockup's card (mockups/portal/Main.dc.html, saView()).
// MOCKUP-CONTRACT.md, "Where the portal's Service accounts card differs from the mockup", lists what differs, and why.
//
// The workflow of one write, as the mockup's:
//   1. Create service account opens a form in the card; a row's kebab menu offers Add role grant, Add SCC grant, Issue token
//      and Delete service account; the ✕ of a managed grant offers its removal. Each opens one panel; a new one replaces it.
//   2. A create or a grant: the portal's own checks (an empty or invalid name, an empty governed key, an empty role) send
//      nothing and say "The check did not run. Fix these:". Else Check (dry run) sends the write with ?dryRun=true and shows
//      the plan: what the API checked, its approval and the files it writes. Submit request stays aria-disabled until a check
//      passes, and again after any change of the form.
//   3. A removal or a delete plans at once, with If-Match: the namespace's etag of the list. Its confirmation shows the dry
//      run and confirms with the action's verb; the delete in the danger style, with no typed name (the owner's rule).
//   4. Submit sends the write that was checked, with one Idempotency-Key per write (crypto.randomUUID): the same write sent
//      again after a refusal or a lost answer keeps it, a changed one gets a new one. A 412 or 428 reads the namespace again,
//      and the removal is planned again on its new etag; the stale etag is never sent again.
//   5. Issue token (#24) is the one direct call: the lifetime's four presets (1 hour by default) and the audiences, then the
//      token once, in a read-only field with Copy. It lives in the panel's state only, and Done, Cancel or any other panel
//      drops it. It is never logged, stored, cached by Query or put in the address.
//   6. A panel that closes (Cancel, Keep, Done, Close) gives the focus back to the control that opened it: Create service
//      account, the row's kebab, or the grant's ✕; to the card when that control is gone. While a submit is in flight the
//      form takes no change and Check (dry run) sends nothing, so the answer shown is the answer of the form on the page.
import { Alert, AlertActionLink, Button, EmptyState, EmptyStateBody, FormGroup, Grid, GridItem, List, ListItem, Skeleton, Stack } from "@patternfly/react-core";
import { LockIcon } from "@patternfly/react-icons";
import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { useIssueToken, useMe, useMetadataKeys, useNamespace, usePlugins, useSaPlan, useServiceAccounts, useSubmitSa } from "../api/hooks";
import type { ChangeRequest, Me, NamespaceView, Outcome, Plan, PlannedSaWrite, QuotaRow, ServiceAccountView } from "../api/hooks";
import { PERMISSION } from "../api/permissions.generated";
import type { ProblemItem } from "../api/problem";
import { Callout, Choices, Panel, Pill, Small, focusAfter, focusBack } from "../components/ui";
import type { Check, Choice } from "../components/ui";
import { SaField, SaPanel, SaTable, SaTokenPanel } from "../components/serviceAccounts";
import type { GrantChip, PanelView, SaMenuItem, SaRowView, TokenView } from "../components/serviceAccounts";
import { grantsIn } from "./access";
import { policyOf } from "./format";
import type { MetaField } from "./metadataForm";
import { heldOffline, heldStatus, MARK, sentence } from "./plan";
import type { TabProps } from "./route";

const LIST = "GET /api/v1/clusters/{cluster_id}/namespaces/{ns}/serviceaccounts";
const PLUGINS = "GET /api/v1/admin/plugins";
const OPS = {
  create: PERMISSION["POST /api/v1/clusters/{cluster_id}/namespaces/{ns}/serviceaccounts"],
  delete: PERMISSION["DELETE /api/v1/clusters/{cluster_id}/namespaces/{ns}/serviceaccounts/{sa}"],
  grant: PERMISSION["POST /api/v1/clusters/{cluster_id}/namespaces/{ns}/serviceaccounts/{sa}/grants"],
  ungrant: PERMISSION["DELETE /api/v1/clusters/{cluster_id}/namespaces/{ns}/serviceaccounts/{sa}/grants/{grant}"],
  scc: PERMISSION["POST /api/v1/clusters/{cluster_id}/namespaces/{ns}/serviceaccounts/{sa}/scc"],
  unscc: PERMISSION["DELETE /api/v1/clusters/{cluster_id}/namespaces/{ns}/serviceaccounts/{sa}/scc/{scc}"],
  token: PERMISSION["POST /api/v1/clusters/{cluster_id}/namespaces/{ns}/serviceaccounts/{sa}/tokens"]
} as const;
/** The ServiceAccounts that OpenShift makes in every namespace: the API refuses each as a name (422 reserved-serviceaccount). */
const PLATFORM = "default, builder or deployer";
/** A ServiceAccount's name: a DNS-1123 subdomain (Kubernetes API conventions, "Names"), as plugins/sa_tokens/router.py checks it. */
const SUBDOMAIN = /^[a-z0-9]([-a-z0-9]*[a-z0-9])?(\.[a-z0-9]([-a-z0-9]*[a-z0-9])?)*$/;
const isSubdomain = (name: string): boolean => name.length <= 253 && SUBDOMAIN.test(name);
/**
 * What a grant of the ClusterRole admin lets the ServiceAccount do, the risk the plan names beside its approval (the owner's
 * decision of 2026-12-02). Kubernetes' user-facing roles: admin "allows read/write access to most resources in a namespace,
 * including the ability to create roles and role bindings within the namespace". The mockup's sentence. No clause about
 * drift: GET .../drift covers only what cmapi creates (Git's folder, core/plan_read.py read_plan), never a Role or
 * RoleBinding cmapi did not create (the owner's decision 28, 2026-12-04; #973).
 */
const ADMIN_RISK = "admin can create Roles and RoleBindings in this namespace outside Git";
/** The lifetimes of a token (D3): 600 s is the API server's floor, 3600 s the default, 86400 s cmapi's bound (sa_tokens). */
const TOKEN_LIVES = [[600, "10 min", "the floor"], [3600, "1 hour", "default"], [28800, "8 hours", ""], [86400, "24 hours", "the most"]] as const;
const DEFAULT_LIFE = 3600;
/**
 * How much earlier than asked an expiry may be and still read as the lifetime asked: the browser's clock and the cluster's
 * differ. TokenRequestSpec.ExpirationSeconds (k8s.io/api authentication/v1): "The token issuer may return a token with a
 * different validity duration so a client needs to check the 'expiration' field in a response."
 */
const CLOCK_SKEW_MS = 5 * 60_000;
const lifeNameOf = (seconds: number): string => TOKEN_LIVES.find(([s]) => s === seconds)?.[1] ?? `${seconds} s`;
/** The answers that say the etag of a removal is not the folder's now (docs/04, If-Match): read the namespace again. */
const PRECONDITION = new Set(["precondition-failed", "precondition-required"]);
const outdated = (o: Outcome<unknown>): boolean => o.state === "refused" && PRECONDITION.has(o.code);
const J = (o: unknown): string => JSON.stringify(o, null, 2);
const check = (s: "pass" | "warn", main: string, note = ""): Check => ({ s, mark: MARK[s], main, note });
const CARD = "sa-card";
const CREATE = "Create service account";
/** The button of the card that opened a panel, by its accessible name: the aria-label of a kebab or of a grant's ✕, or its text. */
const openerOf = (name: string): HTMLElement | undefined =>
  [...document.querySelectorAll<HTMLElement>(`#${CARD} button`)].find((b) => (b.getAttribute("aria-label") ?? b.textContent?.trim()) === name);

/** One open panel of the card. `n` counts the openings, so each one starts with fresh state. */
type Act =
  | { key: "create"; n: number }
  | { key: "grant"; sa: string; n: number }
  | { key: "scc"; sa: string; n: number }
  | { key: "delete"; sa: string; n: number }
  | { key: "token"; sa: string; n: number }
  | { key: "ungrant"; sa: string; grant: string; kind: string; role: string; n: number }
  | { key: "unscc"; sa: string; grant: string; scc: string; n: number };
type ActOf<K extends Act["key"]> = Extract<Act, { key: K }>;
/** An action to open: an Act without its count. */
type Opening = { [K in Act["key"]]: Omit<ActOf<K>, "n"> }[Act["key"]];

/** The rows of the card's table: the API's `managedBy`, in the mockup's words (#920: `other` is the mockup's "by hand"). */
const BY = { cmapi: ["cmapi", "ok"], platform: ["the platform", ""], other: ["by hand", "warn"] } as const;

/** What the card needs of the namespace and the person, worked out once. */
interface Where {
  clusterId: string;
  ns: string;
  env: string;
  path: string;
  me: Me;
  /** The namespace's etag in Git, of the same read as the list: what a removal sends as If-Match. */
  etag: string | null;
  view: NamespaceView | null;
  rows: ServiceAccountView[];
  reread: () => void;
  close: () => void;
  onOpen: (requestId: string) => void;
}

/** The approval of a plan in the mockup's words: who must approve, why, and whether the requester may. */
function approvalOf(plan: Plan, env: string) {
  const a = plan.approval;
  const need = a.slots.reduce((n, x) => n + x.count, 0);
  const groups = [...new Set(a.slots.map((x) => x.group))].join(" + ");
  const rule = `${a.rule}: ${need ? `${need} from ${groups}` : "none needed"}`;
  if ((a.auto && a.auto !== "none-required") || need === 0) {
    const title = a.auto && a.auto !== "none-required" ? `Auto-approved by ${policyOf(a.auto)}` : "No approval needed";
    return { need, rule, tone: "ok", title, text: `${sentence(a.reasons)} The bot's pull request opens at once.`.trim() };
  }
  const self = a.selfApproval ? `Self-approval is allowed in ${env}.` : "The requester cannot approve their own request.";
  return { need, rule, tone: need > 1 ? "warn" : "info", title: `${need} approval${need > 1 ? "s" : ""} in cmapi from ${groups}`,
    text: `${sentence(a.reasons)} ${self} Nothing reaches Git until the count is met.`.trim() };
}

/** "From the dry run: <path> (added)" and the file, for each file the plan writes. */
const filesOf = (plan: Plan): string => Object.entries(plan.changes)
  .map(([path, state]) => `From the dry run: ${path} (${state})${plan.files[path] ? `\n---\n${plan.files[path].replace(/\n$/, "")}` : ""}`).join("\n\n");

/** A refusal as the mockup shows its problem body. The page holds the problem's status, code, detail and errors. */
const problemBody = (o: { status: number; code: string; detail: string; errors: ProblemItem[] }): string =>
  `HTTP ${o.status} · application/problem+json\n${J({ status: o.status, code: o.code, detail: o.detail, ...(o.errors.length ? { errors: o.errors } : {}) })}`;
const errorsText = (errors: ProblemItem[]): string => (errors.length ? `: ${errors.map((e) => `${e.key ? `${e.key} ` : ""}${e.detail ?? e.code}`).join("; ")}` : "");

/** The 202's excerpt and words, as the mockup's panel shows them. */
function sentOf(r: ChangeRequest, ns: string, removal: boolean) {
  const left = (r.approval?.remaining ?? []).reduce((n, x) => n + x.needed, 0);
  return {
    title: `202 Accepted · ${r.requestId} · ${r.status}`,
    text: `${left ? "The approvers are notified. Once approved, the bot's pull request " : "Approved at once: the bot's pull request "}${removal ? "removes it from the namespace's folder" : "adds it to the namespace's folder"}, and the read that confirms the cluster ends the request. Until then the request holds ${ns}: another change is refused with 409 change-pending.`,
    body: `HTTP 202 · application/json (excerpt)\n${J({ requestId: r.requestId, clusterId: r.clusterId, plugin: r.plugin, action: r.action, namespace: r.namespace, status: r.status,
      approval: r.approval && { rule: r.approval.rule, auto: r.approval.auto, selfApproval: r.approval.selfApproval, remaining: r.approval.remaining, approvals: r.approval.approvals }, links: r.links })}`
  };
}

/** One key for each write (#282): the same write sent again keeps it, another write gets a new one. */
function useKeyOf() {
  const held = useRef<{ key: string; write: string } | null>(null);
  return (fingerprint: string): string => {
    if (held.current?.write !== fingerprint) held.current = { key: crypto.randomUUID(), write: fingerprint };
    return held.current.key;
  };
}

/** What a submit answered, as the panel shows it: the 202, a refusal with the mockup's words, or no answer. */
function answerNote(answered: Outcome<ChangeRequest>, where: Where, removal: boolean): Pick<PanelView, "note" | "body"> | null {
  if (answered.state === "ok") {
    const s = sentOf(answered.data, where.ns, removal);
    return { note: { tone: "ok", title: s.title, text: s.text }, body: s.body };
  }
  if (answered.state === "refused") {
    const why = PRECONDITION.has(answered.code) ? `Another change reached ${where.ns}'s folder after this one was read. Read the namespace again and confirm again.`
      : answered.code === "change-pending" ? "Another request took the namespace after the check. Wait for it to end, or cancel it, then submit again." : answered.detail;
    return { note: { tone: "bad", title: `${answered.status} ${answered.code} · not submitted`, text: `${why} No request was stored and nothing was written to Git.` }, body: problemBody(answered) };
  }
  if (answered.state === "error") {
    return { note: { tone: "bad", title: "Not submitted", text: `${answered.cause} Submit again: the same request is sent, and the API makes it at most once.` }, body: null };
  }
  return null;
}

export function ServiceAccountsCard({ row, config, onOpen }: { row: QuotaRow; config: TabProps["config"]; onOpen: (requestId: string) => void }) {
  const me = useMe();
  const env = row.env ?? "";
  const access = me.state === "ok" ? me.data.access : null;
  const canRead = access !== null && grantsIn(access, PERMISSION[LIST], env);
  const nsView = useNamespace(row.clusterId, row.name);
  const list = useServiceAccounts(row.clusterId, row.name, canRead);
  // The plugins are read only for a person who may issue a token and read them: no call that the page would only answer 403 to.
  const asksPlugins = access !== null && grantsIn(access, OPS.token, env) && access.permissions.includes(PERMISSION[PLUGINS]);
  const plugins = usePlugins(asksPlugins);
  const [act, setAct] = useState<Act | null>(null);
  const opened = useRef(0);
  // The accessible name of the control that opened the panel: where the focus goes back to when it closes.
  const opener = useRef<string | null>(null);
  if (me.state !== "ok" || !canRead) return null;

  const may = (op: keyof typeof OPS) => grantsIn(me.data.access, OPS[op], env);
  const view = nsView.state === "ok" ? nsView.data : null;
  const lock = view?.openRequest ?? row.openRequest ?? null;
  // plugins.yaml can stop sa-tokens in an environment (422 plugin-disabled): Issue token is not offered there. A caller who
  // cannot read the plugins, or whose read failed, is offered it, and the API decides.
  const tokens = plugins.state === "ok" ? plugins.data.items.find((p) => p.name === "sa-tokens") : undefined;
  const tokOn = !asksPlugins || (plugins.state === "ok" ? !!tokens?.enabled && !tokens.disabledEnvironments.includes(env) : plugins.state !== "loading");
  // Not read yet: Issue token is not offered, and the card says nothing of plugins.yaml, which it has not read.
  const tokPending = asksPlugins && plugins.state === "loading";
  const canSa = may("create") || may("delete"), canGrant = may("grant"), canTok = may("token");
  const items = list.state === "ok" ? list.data.items : [];
  const etag = items[0]?.etag ?? view?.etag ?? null;
  const path = `/api/v1/clusters/${row.clusterId}/namespaces/${row.name}/serviceaccounts`;
  const start = (next: Opening, focus: string, from: string) => {
    opener.current = from;
    focusAfter(() => setAct({ ...next, n: ++opened.current } as Act), focus);
  };
  const close = () => focusBack(() => setAct(null), () => (opener.current ? openerOf(opener.current) : null), CARD);
  const where: Where = {
    clusterId: row.clusterId, ns: row.name, env, path, me: me.data, etag, view, rows: items,
    reread: () => { list.reload(); nsView.reload(); }, close, onOpen
  };

  const rows: SaRowView[] = items.map((s) => {
    const [managedBy, mTone] = BY[s.managedBy];
    const mine = s.managedBy === "cmapi";
    const edits = mine && canGrant && !lock;
    // The kebab's name: its menu's items go with the menu, so a panel they open gives the focus back to the kebab.
    const menuLabel = `Actions for ${s.name}`;
    const grants: GrantChip[] = s.grants.map((g) => {
      const aria = `Remove ${g.kind} ${g.role} from ${s.name}`;
      return {
        text: `${g.role} · ${g.kind}${s.managedBy === "other" ? " · by hand" : ""}`, tone: g.managed ? "info" : s.managedBy === "other" ? "warn" : "",
        removable: edits && g.managed && may("ungrant"), aria,
        remove: () => start({ key: "ungrant", sa: s.name, grant: g.name, kind: g.kind ?? "", role: g.role ?? "" }, "sa-act", aria)
      };
    });
    const sccs: GrantChip[] = s.sccs.map((g) => {
      const aria = `Remove SCC ${g.scc} from ${s.name}`;
      return {
        text: g.scc, tone: g.scc === "anyuid" ? "warn" : "info", removable: edits && g.managed && may("unscc"), aria,
        remove: () => start({ key: "unscc", sa: s.name, grant: g.name, scc: g.scc }, "sa-act", aria)
      };
    });
    const removed = s.grants.filter((g) => g.managed).length + s.sccs.filter((g) => g.managed).length;
    const menu: SaMenuItem[] = [
      ...(edits ? [
        { label: "Add role grant", why: `a Role of ${row.name}, or a ClusterRole on the ${env} allowlist`, pick: () => start({ key: "grant", sa: s.name }, "sa-role", menuLabel) },
        ...(may("scc") ? [{ label: "Add SCC grant", why: `an SCC on the ${env} allowlist`, pick: () => start({ key: "scc", sa: s.name }, "sa-scc", menuLabel) }] : [])
      ] : []),
      ...(mine && canTok && tokOn ? [{ label: "Issue token", why: "bound and short-lived, shown once · serviceaccounts:token", pick: () => start({ key: "token", sa: s.name }, "sa-tok", menuLabel) }] : []),
      ...(mine && may("delete") && !lock ? [{ label: "Delete service account", why: `with ${removed ? `its ${removed} grant${removed === 1 ? "" : "s"}` : "no grants"}, through a request`, danger: true,
        pick: () => start({ key: "delete", sa: s.name }, "sa-act", menuLabel) }] : [])
    ];
    return {
      name: s.name, managedBy, mTone, on: s.onCluster ? "yes" : "not yet", grants, sccs, menu: menu.length ? menu : null,
      noMenuText: s.managedBy === "platform" ? "the platform's" : s.managedBy === "other" ? "not cmapi's" : lock ? `held by ${lock}` : "read only",
      menuLabel, selected: !!act && "sa" in act && act.sa === s.name
    };
  });

  // Why the card offers less, in the mockup's words. The 403 names its code: the detail is the API's text.
  const held = me.data.access.permissions.includes(OPS.create);
  const off = !canSa && !canGrant && !canTok
    ? { tone: "info", title: `Read only for ${me.data.username}`, text: `Creating, granting and deleting need serviceaccounts:write or grants:write in ${env}, and a token needs serviceaccounts:token. The API answers 403 ${held ? "environment-forbidden" : "forbidden"}.` }
    : lock ? { tone: "warn", title: "Changes not offered: a request holds the namespace",
      text: `Each change here is a request on ${row.name}'s folder, and the API answers 409 change-pending: "${lock} holds ${row.name}" until it ends.${canTok && tokOn ? " A token is not a change request, so Issue token is still offered." : ""}` }
      : null;
  const tokFoot = !tokOn && !tokPending ? `Issue token is not offered on the ${config.instance} instance: plugins.yaml turns sa-tokens off in ${env}, and the API answers 422 plugin-disabled.`
    : !canTok ? `Issue token needs serviceaccounts:token in ${env}, which ${me.data.username}'s roles do not grant.`
      : `Issue token: POST …/serviceaccounts/{sa}/tokens · serviceaccounts:token in ${env} · no Idempotency-Key and no dry run: a retry is a new token, and its answer is never stored.`;

  return (
    <Panel id={CARD} focusable title={`Service accounts · ${row.name}`} pill={<Pill>{`${env} · ${row.clusterId}`}</Pill>}>
      <Small>{`Each ServiceAccount of ${row.name}, read live from ${row.clusterId} beside what Git holds. Only the ones cmapi created can be granted a role or an SCC, given a token or deleted here; the platform's own (default, builder, deployer) and any made by hand are listed and left alone. Each change is a request, approved by the rules and delivered by a pull request.`}</Small>
      {off && <Callout tone={off.tone} title={off.title}>{off.text}</Callout>}
      {may("create") && !lock && (
        <div>
          <Button variant="primary" aria-expanded={act?.key === "create"} aria-controls="sa-act" onClick={() => start({ key: "create" }, "sa-name", CREATE)}>{CREATE}</Button>
        </div>
      )}
      {list.state === "loading" && <Stack hasGutter><span role="status">Loading the service accounts…</span><Skeleton /><Skeleton /></Stack>}
      {list.state === "forbidden" && (
        <EmptyState variant="xs" headingLevel="h4" titleText="You do not have permission to see the service accounts." icon={LockIcon}>
          <EmptyStateBody>{list.detail}</EmptyStateBody>
        </EmptyState>
      )}
      {list.state === "error" && (
        <Alert variant="danger" isInline title="The service accounts did not load." actionLinks={<AlertActionLink onClick={list.reload}>Try again</AlertActionLink>}>{list.cause}</Alert>
      )}
      {list.state === "ok" && (rows.length ? <SaTable rows={rows} /> : <Small>{`No ServiceAccount in ${row.name} on ${row.clusterId} yet.`}</Small>)}
      {act !== null && act.key !== "token" && <WritePanel key={act.n} act={act} where={where} />}
      {act?.key === "token" && <TokenPanel key={act.n} act={act} where={where} />}
      <Small>{`GET ${path} (objects:read): one call, each row with its grants and SCC grants. Writes: POST ${path} and DELETE …/{sa} (serviceaccounts:write); POST …/{sa}/grants or …/{sa}/scc to add, DELETE …/{sa}/grants/{grant} or …/{sa}/scc/{scc} to remove (grants:write). Check with ?dryRun=true. Submit with an Idempotency-Key. A DELETE also sends If-Match: ${JSON.stringify(etag ?? "—")}.`}</Small>
      <Small>{tokFoot}</Small>
    </Panel>
  );
}

function WritePanel({ act, where }: { act: Exclude<Act, ActOf<"token">>; where: Where }) {
  return act.key === "create" || act.key === "grant" || act.key === "scc" ? <AddPanel act={act} where={where} /> : <RemovePanel act={act} where={where} />;
}

/** The required keys of a ServiceAccount's create: the namespace's governed keys that the requester sets (docs/02). */
const governed = (fields: MetaField[]): MetaField[] => fields.filter((f) => f.required && f.derivedFrom === null);
const valueOf = (view: NamespaceView | null, f: MetaField): string => {
  const map = f.kind === "label" ? "labels" : "annotations";
  return view?.git?.[map]?.[f.key] ?? view?.[map]?.[f.key] ?? "";
};

/** Create, Add role grant and Add SCC grant: a form, Check (dry run), then Submit request. */
function AddPanel({ act, where }: { act: ActOf<"create" | "grant" | "scc">; where: Where }) {
  const { clusterId, ns, env } = where;
  const rules = useMetadataKeys();
  const keys = rules.state === "ok" ? governed(rules.data.form.fields) : [];
  const [name, setName] = useState("");
  const [values, setValues] = useState<Record<string, string> | null>(null);
  const [kind, setKind] = useState<"ClusterRole" | "Role">("ClusterRole");
  const [role, setRole] = useState("");
  const [scc, setScc] = useState("");
  const [why, setWhy] = useState("");
  // The write that the last Check asked about, and whether the person has pressed Check since the last change.
  const [checked, setChecked] = useState<PlannedSaWrite | null>(null);
  const [asked, setAsked] = useState(false);
  const [submitted, setSubmitted] = useState<string | null>(null);
  // From the click on Submit to the API's answer. The hook's "sending" reaches React a task later (TanStack Query notifies on
  // a timer), and a retry starts from the last answer's state, so the panel keeps its own flag.
  const [inFlight, setInFlight] = useState(false);
  const plan = useSaPlan(checked);
  const submit = useSubmitSa();
  const keyOf = useKeyOf();
  const note = useRef<HTMLDivElement>(null);
  // The governed keys start with the namespace's values, as the mockup fills Team and Team DL from it.
  const shown = values ?? Object.fromEntries(keys.map((f) => [f.id, valueOf(where.view, f)]));
  // A change forgets the check and the answer. Not while a submit is in flight: its answer would be an answer to another
  // form than the one on the page and would not be shown, and a 202 that is not shown is a request the person does not know of.
  const edit = <T,>(set: (v: T) => void) => (v: T) => { if (inFlight) return; set(v); setChecked(null); setAsked(false); setSubmitted(null); };

  const trimmed = name.trim();
  const local: { field: string; text: string }[] = [];
  let write: PlannedSaWrite;
  if (act.key === "create") {
    if (!trimmed) local.push({ field: "sa-name", text: "Name: enter the ServiceAccount's name." });
    else if (!isSubdomain(trimmed)) local.push({ field: "sa-name", text: `Name: '${trimmed}' is not a ServiceAccount name: a DNS-1123 subdomain of at most 253 characters.` });
    for (const f of keys) if (!(shown[f.id] ?? "").trim()) local.push({ field: `sa-${f.id}`, text: `${f.title ?? f.key}: the ${f.kind} ${f.key} is required.` });
    const pick = (kindOf: MetaField["kind"]) => Object.fromEntries(keys.filter((f) => f.kind === kindOf).map((f) => [f.key, (shown[f.id] ?? "").trim()]));
    write = { clusterId, ns, route: "create", body: { name: trimmed, labels: pick("label"), annotations: pick("annotation"), justification: why.trim() || null } };
  } else if (act.key === "grant") {
    if (!role.trim()) local.push({ field: "sa-role", text: `Role: enter the name of the ${kind}.` });
    write = { clusterId, ns, route: "grant", sa: act.sa, body: { kind, name: role.trim(), justification: why.trim() || null } };
  } else {
    if (!scc.trim()) local.push({ field: "sa-scc", text: "SCC: enter the name of the SCC." });
    write = { clusterId, ns, route: "scc", sa: act.sa, body: { scc: scc.trim(), justification: why.trim() || null } };
  }
  const fingerprint = JSON.stringify(write);
  const isOfForm = checked !== null && JSON.stringify(checked) === fingerprint;
  const planOk = isOfForm && plan.state === "ok" ? plan.data : null;
  const answered = submitted === fingerprint ? submit : null;
  const sent = answered?.state === "ok";
  const errorOf = (field: string) => (asked ? local.find((l) => l.field === field)?.text : undefined);

  const onCheck = () => {
    // Not while a submit is in flight: a check forgets the answer, and the 202 of a request that then holds the namespace
    // would not be shown (check 23-H).
    if (inFlight) return;
    // A create needs the instance's governed keys first: a check before they load would send a body without them.
    if (act.key === "create" && rules.state !== "ok") return;
    setAsked(true);
    setSubmitted(null);
    if (local.length) { setChecked(null); return; }
    // Each Check asks the server again, also for a write that was checked before (#527).
    if (isOfForm) plan.reload(); else setChecked(write);
  };
  const onSubmit = () => {
    if (!planOk || submit.state === "sending" || sent) return;
    setSubmitted(fingerprint);
    setInFlight(true);
    submit.submit(checked!, keyOf(fingerprint)).catch(() => undefined).finally(() => setInFlight(false));
  };
  useEffect(() => { if (answered && answered.state !== "sending" && answered.state !== "idle") note.current?.focus(); }, [answered?.state]);

  // What the dry run checked: a 200 means each passed (plugins/serviceaccounts/router.py and core/access_plan.py refuse otherwise).
  const listOf = (p: Plan): Check[] => {
    const a = approvalOf(p, env);
    const approval = check(a.need ? "warn" : "pass", "Approval", a.rule);
    if (act.key === "create") {
      const meta = p.metadata ? [...Object.entries(p.metadata.labels), ...Object.entries(p.metadata.annotations)].map(([k, v]) => `${k}=${v.value}`) : [];
      return [check("pass", "Name allowed", `${trimmed}: a DNS-1123 subdomain; not ${PLATFORM}`),
        check("pass", "Not in Git, not on the cluster", `the ServiceAccounts of ${ns} listed live on ${clusterId}`),
        check("pass", "Labels and annotations", [...meta, "cmapi adds cmapi.net/managed, cmapi.net/cluster-id and cmapi.net/instance"].join(" · ")), approval];
    }
    if (act.key === "grant") {
      const admin = kind === "ClusterRole" && role.trim() === "admin";
      return [check("pass", "ServiceAccount managed by cmapi", act.sa),
        kind === "ClusterRole" ? check("pass", `On the ${env} allowlist`, "access.yaml clusterRoles") : check("pass", `A Role of ${ns}`, "read live"),
        admin ? check("warn", "admin: its risk", ADMIN_RISK) : check("pass", "Safe to grant, read live", "it writes no RBAC object, cannot escalate, bind or impersonate, and uses no SCC"),
        check("pass", "Subject", `ServiceAccount ${act.sa} in ${ns} only: the body has no subject`), approval];
    }
    return [check("pass", `On the ${env} allowlist`, "access.yaml sccs"), check("pass", `ClusterRole system:openshift:scc:${scc.trim()}`, `read live on ${clusterId}: only use on ${scc.trim()}`),
      check("pass", "Subject", `ServiceAccount ${act.sa} in ${ns} only; the SCC's users and groups are never written`), approval];
  };

  const texts = {
    create: { title: `Create a service account in ${ns}`, why: "What runs as it, for example the team's CI pipeline",
      lede: "Check (dry run) asks cmapi for the plan and writes nothing. Submit request then opens a request: approved by the rules, it becomes a pull request that adds the ServiceAccount to the namespace's folder. It has no access until a role is granted to it." },
    grant: { title: `Grant a role to ${"sa" in act ? act.sa : ""}`, why: "What the ServiceAccount does with the role",
      lede: `The RoleBinding gives ${"sa" in act ? act.sa : ""} the role in ${ns} only. A ClusterRole must be on this environment's allowlist (view, edit or admin; admin needs one more approval); a Role must be one of the namespace, and cmapi reads it live and refuses one that writes RBAC objects, escalates, binds, impersonates or uses an SCC.` },
    scc: { title: `Grant an SCC to ${"sa" in act ? act.sa : ""}`, why: "Why the workload needs it, for example a vendor image that runs as a fixed UID",
      lede: `A RoleBinding to the cluster's ClusterRole system:openshift:scc:<name> lets ${"sa" in act ? act.sa : ""} run pods under that SCC in ${ns}, the way OpenShift grants an SCC through RBAC. cmapi never creates or changes an SCC.` }
  }[act.key];

  const kinds: Choice[] = [["ClusterRole", "on the allowlist"], ["Role", `of ${ns}`]].map(([k, sub]) => ({ label: k, sub, on: kind === k, pick: () => edit(setKind)(k as "ClusterRole" | "Role") }));
  const form = act.key === "create" ? (
    <Stack hasGutter>
      <SaField id="sa-name" label="Name (required)" placeholder="e.g. payments-ci" value={name} onChange={edit(setName)} invalid={!!errorOf("sa-name")} error={errorOf("sa-name")} readOnly={inFlight}
        hint={`A DNS-1123 subdomain, up to 253 characters. Not ${PLATFORM}: the platform makes those in every namespace.`} />
      {rules.state === "loading" && <span role="status">Loading the form…</span>}
      {rules.state === "error" && <Alert variant="danger" isInline title="The form did not load." actionLinks={<AlertActionLink onClick={rules.reload}>Try again</AlertActionLink>}>{rules.cause}</Alert>}
      {keys.length > 0 && (
        <Grid hasGutter>
          {keys.map((f) => (
            <GridItem md={6} key={f.id}>
              <SaField id={`sa-${f.id}`} label={`${f.title ?? f.key} · ${f.kind} ${f.key} (required)`} type={f.format === "email-in-domains" ? "email" : "text"} mono={f.format !== "email-in-domains"}
                value={shown[f.id] ?? ""} onChange={(v) => edit(setValues)({ ...shown, [f.id]: v })} invalid={!!errorOf(`sa-${f.id}`)} error={errorOf(`sa-${f.id}`)} readOnly={inFlight}
                hint={`Filled from the namespace; you can change it. The same rule as the namespace's ${f.kind}.`} />
            </GridItem>
          ))}
        </Grid>
      )}
      {keys.length > 0 && <Small>{"The keys and their rules are this instance's (GET /api/v1/metadata-keys)."}</Small>}
    </Stack>
  ) : act.key === "grant" ? (
    <Stack hasGutter>
      <FormGroup label="Kind of role" role="group" fieldId="sa-kind"><Choices label="Kind of role" options={kinds} /></FormGroup>
      <SaField id="sa-role" label={`${kind} (required)`} placeholder={kind === "ClusterRole" ? "e.g. edit" : "e.g. secret-reader"} value={role} onChange={edit(setRole)}
        invalid={!!errorOf("sa-role")} error={errorOf("sa-role")} readOnly={inFlight}
        hint={kind === "ClusterRole" ? `Check (dry run) says when a ClusterRole is not on the ${env} allowlist, and names the ones that are.` : `A Role that ${ns} holds. One that writes RBAC objects, escalates, binds, impersonates or uses an SCC is refused.`} />
    </Stack>
  ) : (
    <SaField id="sa-scc" label="SCC (required)" placeholder="e.g. nonroot-v2" value={scc} onChange={edit(setScc)} invalid={!!errorOf("sa-scc")} error={errorOf("sa-scc")} readOnly={inFlight}
      hint="An SCC on this environment's allowlist (access.yaml). cmapi binds the cluster's ClusterRole system:openshift:scc:<name>; it never creates or changes an SCC. anyuid adds one platform approval." />
  );

  const answer = answered ? answerNote(answered, where, false) : null;
  const refused = isOfForm && plan.state === "refused" ? plan : null;
  const failed = isOfForm && plan.state === "error" ? plan : null;
  const appr = planOk ? approvalOf(planOk, env) : null;
  const panel: PanelView = {
    title: texts.title, lede: texts.lede, danger: false, form,
    why: { value: why, placeholder: texts.why, onChange: edit(setWhy), readOnly: inFlight },
    list: planOk ? listOf(planOk) : [], rows: [],
    // A check held while the browser is offline is not sent: no plan is on the page, so Submit request stays off (#1016).
    busy: isOfForm && plan.offline ? heldOffline("check") : checked !== null && plan.state === "sending" ? "Checking…" : null,
    note: answer?.note
      ?? (asked && local.length ? { tone: "bad", title: "The check did not run. Fix these:", text: <List>{local.map((l) => <ListItem key={l.field + l.text}>{l.text}</ListItem>)}</List> }
        : refused ? { tone: "bad", title: `The check failed: ${refused.status} ${refused.code} · nothing written`, text: `No request was stored and nothing was written to Git. ${refused.detail}${errorsText(refused.errors)}.` }
          : failed ? { tone: "bad", title: "The check did not complete.", text: failed.cause }
            : appr ? { tone: appr.tone, title: "The check passed (dry run, 200). Nothing is written yet.", text: `${appr.title}. ${appr.text}` } : null),
    body: answer?.body ?? (refused ? problemBody(refused) : planOk ? filesOf(planOk) : null),
    asking: sent ? null : {
      check: onCheck,
      confirm: { label: "Submit request", danger: false, locked: !planOk, loading: submit.state === "sending", onClick: onSubmit },
      keep: { label: "Cancel", onClick: where.close },
      // The held check is sent by itself once the browser is online, so the status says to wait, not to press Check.
      status: isOfForm && plan.offline ? heldStatus("Submit request")
        : !checked && !(asked && local.length) ? "Press Check (dry run) first: Submit request stays off until a check passes."
        : planOk ? "The check passed. Submit request sends this plan." : plan.state === "sending" ? "Press Check (dry run) first: Submit request stays off until a check passes."
          : "The check did not pass: change the form and check again."
    },
    done: sent ? { actions: [{ label: "Open at current step", onClick: () => { where.close(); where.onOpen(answered.data.requestId); } }, { label: "Close", onClick: where.close }] } : null
  };
  return <SaPanel panel={panel} noteRef={note} />;
}

/** A removal: a grant, an SCC grant, or the ServiceAccount with every grant cmapi wrote for it. Its dry run runs at once. */
function RemovePanel({ act, where }: { act: ActOf<"delete" | "ungrant" | "unscc">; where: Where }) {
  const { clusterId, ns, env, path } = where;
  const writeAt = (etag: string): PlannedSaWrite => (act.key === "delete" ? { clusterId, ns, route: "delete", sa: act.sa, etag }
    : act.key === "ungrant" ? { clusterId, ns, route: "ungrant", sa: act.sa, grant: act.grant, etag } : { clusterId, ns, route: "unscc", sa: act.sa, scc: act.scc, etag });
  const [planned, setPlanned] = useState<PlannedSaWrite | null>(() => (where.etag ? writeAt(where.etag) : null));
  const plan = useSaPlan(planned);
  const submit = useSubmitSa();
  const keyOf = useKeyOf();
  const [submitted, setSubmitted] = useState(false);
  const note = useRef<HTMLDivElement>(null);
  // The namespace read again (after a 412 or 428) has a new etag: the same removal is planned on it. Its key stays: the key
  // belongs to the removal, and If-Match is its precondition (plugins/namespaces/router.py, _replay compares the body only).
  useEffect(() => { if (where.etag && (planned === null || ("etag" in planned && planned.etag !== where.etag))) setPlanned(writeAt(where.etag)); }, [where.etag]);
  const answered = submitted ? submit : null;
  const stale = outdated(plan) || (answered !== null && outdated(answered));
  useEffect(() => { if (stale) where.reread(); }, [stale]);
  useEffect(() => { if (answered && answered.state !== "sending" && answered.state !== "idle") note.current?.focus(); }, [answered?.state]);
  const queries = useQueryClient();
  const forbidden = answered?.state === "refused" && answered.status === 403;
  useEffect(() => { if (forbidden) void queries.invalidateQueries({ queryKey: ["me"] }); }, [forbidden]);

  const row = where.rows.find((s) => s.name === act.sa);
  const removed: [string, string][] = act.key === "delete"
    ? [...(row?.grants ?? []).filter((g) => g.managed).map((g): [string, string] => [g.name, `${g.role} · ${g.kind}`]), ...(row?.sccs ?? []).filter((g) => g.managed).map((g): [string, string] => [g.name, `SCC ${g.scc}`])]
    : [[act.grant, act.key === "unscc" ? `SCC ${act.scc}` : `${act.role} · ${act.kind}`]];
  const fingerprint = JSON.stringify(planned && { ...planned, etag: undefined });
  const planOk = plan.state === "ok" ? plan.data : null;
  const sent = answered?.state === "ok";
  const onConfirm = () => {
    if (!planOk || !planned || submit.state === "sending" || sent) return;
    setSubmitted(true);
    submit.submit(planned, keyOf(fingerprint)).catch(() => undefined);
  };
  const perm = act.key === "delete" ? OPS.delete : act.key === "ungrant" ? OPS.ungrant : OPS.unscc;
  const call = act.key === "delete" ? `DELETE ${path}/${act.sa}` : act.key === "ungrant" ? `DELETE ${path}/${act.sa}/grants/${act.grant}` : `DELETE ${path}/${act.sa}/scc/${act.scc}`;
  const base = `clusters/${clusterId}/namespaces/${ns}/`;
  const appr = planOk ? approvalOf(planOk, env) : null;
  const findings = (planOk?.findings ?? []).map((f) => check("warn", String(f.rule ?? "finding"), String(f.message ?? "")));
  const list: Check[] = planOk && appr ? [
    check("pass", `${perm} in ${env}`, where.me.roles.join(", ")), check("pass", "If-Match matches the ETag", planOk.etag ?? ""), check("pass", `No open request on ${ns}`, ""),
    ...removed.map(([name, what]) => check("pass", `Removes RoleBinding ${name}`, what)), ...findings, check(appr.need ? "warn" : "pass", "Approval", appr.rule)
  ] : [];
  const rows = planOk ? [{ k: "Dry run", v: `${call}?dryRun=true · 200 · no request opened` },
    { k: "Removes", v: act.key === "delete" ? `${base}serviceaccounts.yaml: ${act.sa}${removed.length ? `; rolebindings.yaml: ${removed.map((r) => r[0]).join(", ")}` : ""}` : `${base}rolebindings.yaml: ${act.grant}` }] : [];
  const refused = plan.state === "refused" ? plan : null;
  const answer = answered ? answerNote(answered, where, true) : null;
  const panel: PanelView = act.key === "delete" ? {
    title: `Delete ${act.sa} from ${ns}?`, danger: true,
    lede: `This opens a request; nothing is removed now. After its approval the bot's pull request removes ${act.sa}${removed.length ? " and every grant cmapi wrote for it" : ""} from Git, and the delivery removes them from the cluster. Pods that run as ${act.sa} lose its access, and every token issued for it stops working: Kubernetes keeps no record of tokens, so deleting the ServiceAccount is how they are all revoked.`,
    form: null, why: null, list, rows, busy: null, note: null, body: null, asking: null, done: null
  } : {
    title: `${act.key === "unscc" ? `Remove SCC ${act.scc}` : `Remove ${act.role}`} from ${act.sa}?`, danger: false,
    lede: `This opens a request that removes RoleBinding ${act.grant}: ${act.sa} loses ${act.key === "unscc" ? `the SCC ${act.scc}` : `${act.kind} ${act.role}`} in ${ns} once it is approved and delivered. Nothing changes before that.`,
    form: null, why: null, list, rows, busy: null, note: null, body: null, asking: null, done: null
  };
  // A check held while the browser is offline is not sent: no plan is on the page, so the confirm stays off (#1016).
  panel.busy = plan.offline ? heldOffline("check") : plan.state === "sending" ? "Checking…" : null;
  panel.note = answer?.note ?? (refused ? { tone: "bad", title: `The check failed: ${refused.status} ${refused.code} · nothing written`, text: `No request was stored and nothing was written to Git. ${refused.detail}${errorsText(refused.errors)}.` }
    : plan.state === "error" ? { tone: "bad", title: "The check did not complete.", text: plan.cause }
      : appr ? { tone: appr.tone, title: appr.title, text: appr.text } : null);
  panel.body = answer?.body ?? (refused ? problemBody(refused) : null);
  const confirmLabel = act.key === "delete" ? "Delete service account" : act.key === "unscc" ? "Remove SCC grant" : "Remove grant";
  panel.asking = sent ? null : {
    check: null,
    confirm: { label: confirmLabel, danger: act.key === "delete", locked: !planOk, loading: submit.state === "sending", onClick: onConfirm },
    keep: { label: act.key === "delete" ? "Keep service account" : "Keep grant", onClick: where.close },
    status: plan.offline ? heldStatus(confirmLabel) : ""
  };
  panel.done = sent ? { actions: [{ label: "Open at current step", onClick: () => { where.close(); where.onOpen(answered.data.requestId); } }, { label: "Close", onClick: where.close }] } : null;
  return <SaPanel panel={panel} noteRef={note} />;
}

/** "200 OK · token for payments-deployer · expires 2026-12-03T14:56:07Z": the API's expiry, to the second, in UTC. */
const expiryOf = (iso: string): string => { const d = new Date(iso); return Number.isNaN(d.getTime()) ? iso : `${d.toISOString().slice(0, 19)}Z`; };

/**
 * Issue token (#24). The answer is held by useIssueToken in this component's state only: closing the panel unmounts it and the
 * token goes with it. The copy is the browser's to refuse (an insecure context, a denied permission, a document without the
 * focus: navigator.clipboard.writeText rejects with NotAllowedError), and the panel says which happened.
 */
function TokenPanel({ act, where }: { act: ActOf<"token">; where: Where }) {
  const { clusterId, ns, env, path } = where;
  const [life, setLife] = useState(DEFAULT_LIFE);
  const [aud, setAud] = useState("");
  const [copied, setCopied] = useState<"yes" | "no" | null>(null);
  const token = useIssueToken();
  const ok = useRef<HTMLDivElement>(null);
  useEffect(() => { if (token.state === "ok") ok.current?.focus(); }, [token.state]);
  const auds = aud.trim() ? aud.split(",").map((s) => s.trim()) : [];
  // The words of a 200 are about the call that was sent, not about the form, which can change while the call is in flight,
  // and about the expiry the cluster granted, which can be shorter than the lifetime asked (check 24-E).
  const asked = token.sent;
  const askedLife = asked?.body.expirationSeconds ?? DEFAULT_LIFE;
  const askedAuds = asked?.body.audiences ?? [];
  const short = token.state === "ok" && asked !== null && Date.parse(token.data.expiresAt) < asked.at + askedLife * 1000 - CLOCK_SKEW_MS;
  const close = () => { token.discard(); where.close(); };
  const issue = () => {
    setCopied(null);
    void token.issue({ clusterId, ns, sa: act.sa }, { expirationSeconds: life, ...(auds.length ? { audiences: auds } : {}) });
  };
  const copy = () => {
    if (token.state !== "ok") return;
    let write: Promise<void> | null = null;
    try { write = navigator.clipboard ? navigator.clipboard.writeText(token.data.token) : null; } catch { write = null; }
    if (write) write.then(() => setCopied("yes"), () => setCopied("no")); else setCopied("no");
  };
  const lives: Choice[] = TOKEN_LIVES.map(([s, label, sub]) => ({ label, sub: sub || `${s} s`, on: s === life, pick: () => setLife(s) }));
  const tok: TokenView = {
    title: `Issue a token for ${act.sa}`,
    lede: `A TokenRequest for ${act.sa}: a bearer token bound to its audiences and its lifetime, for a pipeline or a tool outside the cluster. It is the one direct call: no request, no approval and no Git. You see it once.`,
    rows: [{ k: "Call", v: `POST ${path}/${act.sa}/tokens` }, { k: "Permission", v: `serviceaccounts:token in ${env} (${where.me.roles.join(", ")})` },
      { k: "Audit", v: "who asked, the ServiceAccount, the expiry and the audiences; never the token" }],
    asking: token.state === "ok" || token.state === "refused" ? null : {
      lives, lifeHint: "From 10 minutes to 24 hours; 1 hour unless you choose. The cluster may grant less: the expiry in the answer is the one that counts.",
      aud, onAud: setAud, issue, issuing: token.state === "sending", keep: close
    },
    issued: token.state !== "ok" ? null : {
      okTitle: `200 OK · token for ${act.sa} · expires ${expiryOf(token.data.expiresAt)}`,
      okText: `${short ? `Valid until ${expiryOf(token.data.expiresAt)} (the cluster granted less than the ${lifeNameOf(askedLife)} asked)` : `Valid for ${lifeNameOf(askedLife)}`}, for ${token.data.audiences.length && askedAuds.length ? token.data.audiences.join(", ") : "the cluster's API server"}. The issuance is recorded in the audit log without the token.`,
      value: token.data.token, copyLabel: copied === "yes" ? "Copied" : "Copy token",
      copyHint: copied === "yes" ? "Copied to the clipboard." : copied === "no" ? "This browser did not allow the copy: select the token and copy it yourself." : "",
      copy,
      body: `HTTP 200 · application/json · Cache-Control: no-store (excerpt)\n${J({ clusterId: token.data.clusterId, namespace: token.data.namespace, serviceAccount: token.data.serviceAccount,
        token: "(the token above: not shown again)", expiresAt: token.data.expiresAt, audiences: token.data.audiences })}`,
      done: close, extra: []
    },
    refused: token.state === "refused" ? {
      title: `${token.status} ${token.code} · no token issued`,
      text: token.code === "validation-failed" ? "Use up to 10 distinct audiences of 1–253 visible ASCII characters each." : token.detail,
      body: problemBody(token), actions: [{ label: "Close", onClick: close }]
    } : null,
    failed: token.state === "error" ? { title: "No token issued.", text: token.cause, retry: issue } : null
  };
  return <SaTokenPanel tok={tok} okRef={ok} />;
}

