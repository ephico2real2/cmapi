// The Access tab (#15) on the API: the mockup's accessView() (mockups/portal/Main.dc.html), built from the calls its footnotes name.
// MOCKUP-CONTRACT.md, "Where the portal's Clusters and Access tabs differ from the mockup", lists what differs.
//
// The workflow, step by step:
//   1. The cluster chips are GET /api/v1/clusters; the kind buttons pick one of five lists of the cluster, read live through its
//      reader (objects:read): .../clusterroles, /clusterrolebindings, /sccs, /users or /groups, with the filter as `q` and the
//      API's cursors. A cluster that does not answer is 503 cluster-unreachable, shown as such and never as an empty list.
//      Each object is listed as it is, a binding with who made it: no finding and no mark on what cmapi did not create (the
//      owner's decision 29, #986).
//   2. Show grants on a user or a group reads it (.../users/{name} or .../groups/{name}) and every grant that reaches it
//      (.../bindings), each with its path: direct, group, scc-users, scc-groups or scc-rbac.
//   3. Find a person: from two characters, GET /api/v1/directory/users?q= lists up to ten people; picking one reads them
//      (GET /api/v1/directory/users/{username}) and asks the cluster for their User: a 404 says OpenShift has none yet. The
//      employee ID is in the answer to an operator only. "Show <name>'s grants" opens step 2 for them.
//   Nothing here writes.
import { useEffect, useRef, useState } from "react";
import { useClusters, useMe } from "../api/hooks";
import type { Me } from "../api/hooks";
import { useAccessList, useDirectorySearch, useDirectoryUser, useSubject, useSubjectGrants } from "../api/hooks/clusters";
import type { AccessKind, AccessPage, ReadCoverage, SubjectKind } from "../api/hooks/clusters";
import { AccessView } from "../components/clusters/AccessView";
import type { AccessVM } from "../components/clusters/AccessView";
import { cells } from "../components/clusters/parts";
import type { RowView } from "../components/clusters/parts";
import { Callout, focusAfter, focusBack } from "../components/ui";
import { grantsIn } from "./access";
import { blockedOf, whenOf } from "./clustersParts";
import type { TabProps } from "./route";

const VIEWS: [AccessKind, string][] = [["clusterroles", "ClusterRoles"], ["clusterrolebindings", "ClusterRoleBindings"], ["sccs", "SCCs"], ["users", "Users"], ["groups", "Groups"]];
const KIND_NAME: Record<AccessKind, string> = { clusterroles: "ClusterRole", clusterrolebindings: "ClusterRoleBinding", sccs: "SecurityContextConstraints", users: "User", groups: "Group" };
/** The words of each path of a grant (identity_read's `path`), the mockup's PATH_WORDS. */
const PATH_WORDS: Record<string, string> = { direct: "bound to them by name", group: "through a group", "scc-users": "named in the SCC's users", "scc-groups": "a group named in the SCC's groups", "scc-rbac": "an RBAC grant of the SCC's use" };
const TYPE_MS = 300;
const list = (items: string[] | null | undefined): string => (items == null ? "—" : items.join(", ") || "none");

/** What a ClusterRole's rules allow, in the mockup's words: "get, list, watch on namespaces, resourcequotas", "* on *, and every non-resource URL". */
function allows(rules: { verbs: string[]; resources: string[]; resourceNames: string[]; nonResourceURLs: string[] }[], aggregated: boolean | null | undefined): string {
  const parts = rules.map((r) => {
    const on = r.resources.length ? `${r.verbs.join(", ")} on ${r.resources.join(", ")}${r.resourceNames.length ? ` ${r.resourceNames.join(", ")}` : ""}` : "";
    const urls = r.nonResourceURLs.length ? (r.nonResourceURLs.includes("*") ? "every non-resource URL" : `${r.verbs.join(", ")} on ${r.nonResourceURLs.join(", ")}`) : "";
    return [on, urls].filter(Boolean).join(", and ");
  }).filter(Boolean);
  return `${parts.join("; ") || "nothing"}${aggregated ? " (aggregated)" : ""}`;
}

export function AccessTab(props: TabProps) {
  const me = useMe();
  if (me.state !== "ok") return blockedOf(me, { loading: "Loading your access…", forbidden: "You do not have permission to see access.", error: "Your access did not load." });
  return <Access me={me.data} {...props} />;
}

function Access({ me, config, params, setParams }: { me: Me } & TabProps) {
  const clusters = useClusters();
  const items = clusters.state === "ok" ? clusters.data.items : [];
  const c = items.find((x) => x.clusterId === params.get("cluster")) ?? items[0];
  const id = c?.clusterId ?? "";
  const view = (VIEWS.find(([k]) => k === params.get("view"))?.[0]) ?? "users";
  const allowed = !!c && grantsIn(me.access, "objects:read", c.environment);

  const [typed, setTyped] = useState("");
  const [q, setQ] = useState("");
  const [cursor, setCursor] = useState<string | null>(null);
  useEffect(() => {
    const t = setTimeout(() => { setQ(typed.trim()); setCursor(null); }, TYPE_MS);
    return () => clearTimeout(t);
  }, [typed]);
  const page = useAccessList(id, view, q, cursor, allowed);

  // `from`: the control that opened the grants, a row's Show grants or Find a person's "Show <name>'s grants". Close gives it the
  // focus back (WCAG 2.2, 2.4.3; WAI-ARIA APG, Dialog pattern: "focus returns to the element that invoked the dialog").
  const [sel, setSel] = useState<{ kind: SubjectKind; name: string; from: "row" | "person" } | null>(null);
  const [grantCursor, setGrantCursor] = useState<string | null>(null);
  const subject = useSubject(id, sel?.kind ?? "User", sel?.name ?? "", allowed && !!sel);
  const grants = useSubjectGrants(id, sel?.kind ?? "User", sel?.name ?? "", grantCursor, allowed && !!sel);
  const selRef = useRef<HTMLDivElement>(null);
  const showGrants = (kind: SubjectKind, name: string, from: "row" | "person") => {
    setGrantCursor(null);
    focusAfter(() => setSel({ kind, name, from }), "ac-sel");
  };

  const [dirTyped, setDirTyped] = useState("");
  const [dq, setDq] = useState("");
  const [dsel, setDsel] = useState("");
  useEffect(() => {
    const t = setTimeout(() => setDq(dirTyped.trim()), TYPE_MS);
    return () => clearTimeout(t);
  }, [dirTyped]);
  const found = useDirectorySearch(dsel ? "" : dq);
  const person = useDirectoryUser(dsel);
  const theirUser = useSubject(id, "User", dsel, allowed && !!dsel);

  const pickCluster = (cid: string) => {
    setSel(null);
    setCursor(null);
    setParams({ cluster: cid, view });
  };
  const pickView = (k: AccessKind) => {
    setTyped("");
    setQ("");
    setCursor(null);
    setParams({ cluster: id, view: k });
  };

  // ---------- the list
  const unreachable = page.state === "error" && page.code === "cluster-unreachable";
  const data: AccessPage | null = page.state === "ok" && page.data.kind === view ? page.data : null;
  const showGrantsCell = (kind: SubjectKind, name: string) => ({ t: "Show grants", btn: true, aria: `Show grants: ${kind.toLowerCase()} ${name}`, pick: () => showGrants(kind, name, "row") });
  const table = ((): { cols: string[]; rows: RowView[] } => {
    if (!data) return { cols: [], rows: [] };
    switch (data.kind) {
      case "clusterroles": return { cols: ["ClusterRole", "Aggregated", "What it allows"], rows: data.list.items.map((r) => ({ cells: cells([r.name, r.aggregated ? "yes" : "no", allows(r.rules, r.aggregated)]) })) };
      case "clusterrolebindings": return { cols: ["ClusterRoleBinding", "ClusterRole", "Subjects", "Managed by"],
        rows: data.list.items.map((b) => ({ cells: cells([b.name, b.roleRef.name, b.subjects.map((s) => `${s.kind} ${s.namespace ? `${s.namespace}/` : ""}${s.name}`).join(", ") || "none",
          b.managedBy ?? "not cmapi"]) })) };
      case "sccs": return { cols: ["SCC", "Priority", "Privileged", "Run as user", "Users", "Groups", "Volumes"],
        rows: data.list.items.map((x) => ({ cells: cells([x.name, x.priority == null ? "—" : String(x.priority), x.allowPrivilegedContainer ? "yes" : "no", x.runAsUser, list(x.users), list(x.groups), list(x.volumes)]) })) };
      case "users": return { cols: ["User", "Full name", "Identities", "Groups", ""],
        rows: data.list.items.map((u) => ({ cells: cells([u.name, u.fullName, list(u.identities), list(u.groups), showGrantsCell("User", u.name)]) })) };
      case "groups": return { cols: ["Group", "Users", ""], rows: data.list.items.map((g) => ({ cells: cells([g.name, list(g.users), showGrantsCell("Group", g.name)]) })) };
    }
  })();
  const coverage: ReadCoverage | undefined = data?.list.coverage.find((x) => x.kind === KIND_NAME[view]);
  const watch = coverage ? ` · ${KIND_NAME[view]} watch: ${coverage.state}${coverage.cacheAgeSeconds == null ? "" : `, ${coverage.cacheAgeSeconds} s old`}` : "";
  const info = data?.list.page;
  const since = c && c.status !== "connected" ? `${id} is ${c.status} since ${whenOf(c.statusSince)}` : `${id}: ${page.state === "error" ? page.cause : ""}`;

  // ---------- the subject
  const subj = subject.state === "ok" ? subject.data : null;
  const selInfo: { k: string; v: string }[] = !sel || !subj ? [] : sel.kind === "User"
    ? [{ k: "Full name", v: subj.user?.fullName ?? "—" }, { k: "Identities", v: list(subj.user?.identities) }, { k: "Groups", v: list(subj.user?.groups) }]
    : [{ k: "Users", v: list(subj.group?.users) }];
  const grantList = grants.state === "ok" ? grants.data : null;
  const grantRows = (grantList?.items ?? []).map((g) => ({ cells: cells([g.kind, g.name, g.namespace ?? "cluster-wide", g.roleRef ? `${g.roleRef.kind} ${g.roleRef.name}` : "—",
    `${PATH_WORDS[g.path] ?? g.path} (${g.path})`, g.via ?? "—", g.managedBy ?? "not cmapi"]) }));
  // A user or a group that the cluster does not have still has the grants that name it (identity_read): only other failures block.
  const subjectMissing = subject.state === "error" && subject.code === "object-not-found";
  if (sel && subjectMissing) selInfo.push({ k: sel.kind, v: `${id} has no ${sel.kind} ${sel.name}; the grants that name it are listed` });

  // ---------- the directory
  const people = found.state === "ok" ? found.data.items : [];
  const p = person.state === "ok" ? person.data : null;
  const isUser = theirUser.state === "ok";
  // Their User on the cluster: none yet (404), not read yet, or a read that failed, each said under the person.
  const userText = theirUser.state === "error" && theirUser.code === "object-not-found" ? `${dsel} has no User on ${id} yet: OpenShift makes one at the first sign-in.`
    : theirUser.state === "loading" ? `Looking for ${dsel}'s User on ${id}…` : theirUser.state === "error" ? `${dsel}'s User on ${id} did not load: ${theirUser.cause}`
    : theirUser.state === "forbidden" ? `${dsel}'s User on ${id} is not yours to read: ${theirUser.detail}` : "";

  const ac: AccessVM = {
    clusterOpts: items.map((x) => ({ label: x.clusterId, on: x === c ? "true" : "false", pick: () => pickCluster(x.clusterId) })),
    viewOpts: VIEWS.map(([k, label]) => ({ label, on: k === view ? "true" : "false", pick: () => pickView(k) })),
    q: typed, onType: (e) => setTyped(e.target.value),
    range: unreachable ? "—" : info ? `${info.total ? `${info.from}–${info.to} of ${info.total}` : "0"}${watch}` : "—",
    up: !unreachable, down: unreachable,
    downText: `${since}: the API answers 503 cluster-unreachable, never an empty list, so nothing is shown as if it had no grants.`,
    cols: table.cols, rows: table.rows, none: !!data && !table.rows.length, noneText: `No ${KIND_NAME[view]} on ${id} matches "${q}".`,
    call: `GET /api/v1/clusters/${id}/${view}${q ? `?q=${encodeURIComponent(q)}` : ""}`,
    hasSel: !!sel && allowed, selTitle: sel ? `${sel.kind} ${sel.name} on ${id}` : "",
    selCall: sel ? `GET /api/v1/clusters/${id}/${sel.kind === "User" ? "users" : "groups"}/${sel.name} · …/bindings` : "",
    selInfo, grants: grantRows, noGrants: !!grantList && !grantRows.length,
    clearSel: () => {
      if (!sel) return;
      const row = () => document.querySelector<HTMLElement>(`#ac-list button[aria-label="${CSS.escape(`Show grants: ${sel.kind.toLowerCase()} ${sel.name}`)}"]`);
      const person = () => [...document.querySelectorAll<HTMLElement>("button")].find((b) => b.textContent?.trim() === `Show ${sel.name}'s grants on ${id}`);
      // The opener, else the subject's row, else the list: "focus is set on another element that provides logical work flow".
      focusBack(() => setSel(null), () => (sel.from === "person" ? person() ?? row() : row()), "ac-list");
    },
    dir: {
      q: dirTyped, onType: (e) => { setDirTyped(e.target.value); setDsel(""); },
      open: dq.length >= 2 && !dsel && people.length > 0,
      items: people.map((x) => ({ label: x.username, sub: `${x.name} · ${x.email ?? "no email"}`, pick: () => { setDsel(x.username); setDirTyped(x.username); setDq(x.username); } })),
      none: dq.length >= 2 && !dsel && found.state === "ok" && !people.length,
      has: !!p, rows: p ? [{ k: "Name", v: p.name }, { k: "Email", v: p.email ?? "—" }, { k: "Employee ID", v: "employeeId" in p ? p.employeeId ?? "—" : "shown to an operator only" }] : [],
      isUser, notUser: !!p && !isUser && allowed, notUserText: userText,
      grants: () => { if (view !== "users") pickView("users"); showGrants("User", dsel, "person"); }, grantsLabel: `Show ${dsel}'s grants on ${id}`
    }
  };

  const pager = (info: { prevCursor: string | null; nextCursor: string | null } | undefined, go: (cursor: string | null) => void) =>
    info && (info.prevCursor || info.nextCursor) ? { prev: () => go(info.prevCursor), next: () => go(info.nextCursor), prevDis: !info.prevCursor, nextDis: !info.nextCursor } : null;
  const clustersBlocked = blockedOf(clusters, { loading: "Loading clusters…", forbidden: "You do not have permission to see the clusters.", error: "The clusters did not load." });
  const listBlocked = clustersBlocked ?? (!c ? <Callout tone="info" title="No cluster is known to this instance." />
    : !allowed ? <Callout tone="info" title="Not shown: objects:read is not granted">{`The lists of ${id} need objects:read in ${c.environment}.`}</Callout>
    : unreachable ? <></>
    : blockedOf(page.state === "ok" && !data ? { state: "loading" as const, reload: page.reload } : page, { loading: "Loading the list…", forbidden: "You do not have permission to see this list.", error: "The list did not load." }));
  const selBlocked = !sel ? null
    : blockedOf(subject.state === "ok" || subjectMissing ? grants : subject, { loading: "Loading the grants…", forbidden: "You do not have permission to see the grants.", error: "The grants did not load." });
  const dirBlocked = dsel || dq.length < 2 ? null : blockedOf(found, { loading: "Searching…", forbidden: "You do not have permission to search the directory.", error: "The search did not load." });
  const personBlocked = dsel ? blockedOf(person, { loading: "Loading the person…", forbidden: "You do not have permission to see this person.", error: "The person did not load." }) : null;
  return (
    <AccessView ac={ac} instLabel={config.instance} portal={{
      list: listBlocked, listBusy: page.state === "ok" && page.refreshing, pager: pager(info, setCursor),
      sel: selBlocked ?? undefined, grantsPager: pager(grantList?.page, setGrantCursor), dir: dirBlocked ?? undefined, person: personBlocked ?? undefined, selRef
    }} />
  );
}
