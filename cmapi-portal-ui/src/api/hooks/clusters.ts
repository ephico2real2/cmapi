// The hooks of the Clusters and Access tabs (#15, #21, #26): one typed hook for each endpoint they read, and the three writes of
// the Clusters tab (Probe now, Run snapshot now, the adoption scan). Server data lives in TanStack Query, as in ../hooks.ts.
import { keepPreviousData, useMutation, useQueries, useQuery, useQueryClient } from "@tanstack/react-query";
import { resultOf, useApi, useOneAtATime } from "../hooks";
import type { Result } from "../hooks";
import { problemOf } from "../problem";
import type { components } from "../schema.generated";

type S = components["schemas"];
export type ClusterView = S["ClusterView"];
export type ClusterHealth = S["ClusterHealth"];
export type ClusterSync = S["ClusterSync"];
export type ClusterSnapshot = S["ClusterSnapshot"];
export type ClusterHistory = S["ClusterCapacityHistory"];
export type SnapshotRun = S["SnapshotRun"];
export type AdoptionScanView = S["AdoptionScanView"];
export type RoleList = S["RoleList"];
export type BindingList = S["BindingList"];
export type SccList = S["SccList"];
export type UserList = S["UserList"];
export type GroupList = S["GroupList"];
export type UserRead = S["UserRead"];
export type GroupRead = S["GroupRead"];
export type AccessGrantList = S["AccessGrantList"];
export type DirectoryUsers = S["DirectoryUsers"];
export type DirectoryUser = S["DirectoryUser"];
export type ReadCoverage = S["ReadCoverage"];
export type PageInfo = S["PageInfo"];

/** What a write answered: not sent, in flight, its 2xx, the API's refusal with its problem body, or no answer. */
export type Answer<T> =
  | { state: "idle" }
  | { state: "sending" }
  | { state: "ok"; status: number; data: T }
  | { state: "refused"; status: number; code: string; detail: string; problem: Record<string, unknown> }
  | { state: "lost" };

/** A refusal of a write, kept whole: the panel shows its body as the API sent it (RFC 9457 extension members too). */
export class Refused extends Error {
  constructor(readonly status: number, readonly code: string, readonly detail: string, readonly problem: Record<string, unknown>) {
    super(`${status} ${code}`);
    this.name = "Refused";
  }
}

const refusedOf = (response: Response, error: unknown): Refused => {
  const p = problemOf(response, error);
  const body = typeof error === "object" && error !== null ? error as Record<string, unknown> : { status: p.status, code: p.code, detail: p.detail };
  return new Refused(p.status, p.code, p.detail, body);
};

/**
 * One write: its answer and how to send it. One call at a time (useOneAtATime): a second press while the first is in flight
 * sends nothing. `onDone` runs after a 2xx, to read again what the write changed.
 */
function useWrite<A, T>(send: (a: A) => Promise<{ data?: T; error?: unknown; response: Response }>, onDone?: (a: A) => void) {
  const mutation = useMutation({
    mutationFn: async (a: A) => {
      const { data, error, response } = await send(a);
      if (data === undefined || !response.ok) throw refusedOf(response, error);
      return { status: response.status, data };
    },
    onSuccess: (_, a) => onDone?.(a)
  });
  const run = useOneAtATime((a: A) => mutation.mutateAsync(a).catch(() => undefined));
  let answer: Answer<T>;
  if (mutation.isPending) answer = { state: "sending" };
  else if (mutation.error instanceof Refused) {
    const e = mutation.error;
    answer = { state: "refused", status: e.status, code: e.code, detail: e.detail, problem: e.problem };
  } else if (mutation.error) answer = { state: "lost" };
  else if (mutation.data) answer = { state: "ok", ...mutation.data };
  else answer = { state: "idle" };
  return { answer, run: (a: A) => void run(a), reset: mutation.reset };
}

const read = <T,>(r: { data?: T; error?: unknown; response: Response }): T => {
  if (r.data === undefined) throw problemOf(r.response, r.error);
  return r.data;
};

/** GET /api/v1/clusters/{cluster_id}: the open cluster, read live (the list may be older). */
export function useCluster(id: string): Result<ClusterView> & { reload: () => void } {
  const api = useApi();
  const query = useQuery({ queryKey: ["cluster", id], enabled: id !== "",
    queryFn: async ({ signal }) => read(await api.GET("/api/v1/clusters/{cluster_id}", { params: { path: { cluster_id: id } }, signal })) });
  return { ...resultOf(query), reload: () => void query.refetch() };
}

/** GET /api/v1/clusters/{cluster_id}/health: its watches and nodes, from what cmapi already holds. */
export function useClusterHealth(id: string): Result<ClusterHealth> & { reload: () => void } {
  const api = useApi();
  const query = useQuery({ queryKey: ["cluster-health", id], enabled: id !== "",
    queryFn: async ({ signal }) => read(await api.GET("/api/v1/clusters/{cluster_id}/health", { params: { path: { cluster_id: id } }, signal })) });
  return { ...resultOf(query), reload: () => void query.refetch() };
}

const syncQuery = (api: ReturnType<typeof useApi>, id: string, enabled: boolean) => ({
  queryKey: ["cluster-sync", id], enabled: enabled && id !== "", staleTime: 60_000,
  queryFn: async ({ signal }: { signal: AbortSignal }) => read(await api.GET("/api/v1/clusters/{cluster_id}/sync", { params: { path: { cluster_id: id } }, signal }))
});

/** GET /api/v1/clusters/{cluster_id}/sync: Argo CD's view of the cluster, or why there is none (objects:read). */
export function useClusterSync(id: string, enabled = true): Result<ClusterSync> & { reload: () => void } {
  const api = useApi();
  const query = useQuery(syncQuery(api, id, enabled));
  return { ...resultOf(query), reload: () => void query.refetch() };
}

/**
 * The delivery mode of each listed cluster: its GET .../sync, the one answer that names it (ClusterView has no mode; #968). Kept a
 * minute, so the list does not read Argo CD again on every visit. A cluster whose read fails has no mode to show.
 */
export function useClusterModes(ids: string[], enabled: boolean): Map<string, string> {
  const api = useApi();
  const results = useQueries({ queries: ids.map((id) => syncQuery(api, id, enabled)) });
  return new Map(ids.flatMap((id, i) => (results[i].data ? [[id, results[i].data.mode] as [string, string]] : [])));
}

/** GET /api/v1/clusters/{cluster_id}/capacity: the newest complete snapshot, by scope, as placement reads it. */
export function useClusterCapacity(id: string, enabled = true): Result<ClusterSnapshot> & { reload: () => void } {
  const api = useApi();
  const query = useQuery({ queryKey: ["cluster-capacity", id], enabled: enabled && id !== "",
    queryFn: async ({ signal }) => read(await api.GET("/api/v1/clusters/{cluster_id}/capacity", { params: { path: { cluster_id: id } }, signal })) });
  return { ...resultOf(query), reload: () => void query.refetch() };
}

/** GET .../capacity/history?scope=cluster&resolution=1h from `from`: today's commitment by hour. */
export function useClusterHistory(id: string, from: string, enabled = true): Result<ClusterHistory> & { reload: () => void } {
  const api = useApi();
  const query = useQuery({ queryKey: ["cluster-history", id, from], enabled: enabled && id !== "",
    queryFn: async ({ signal }) => read(await api.GET("/api/v1/clusters/{cluster_id}/capacity/history", {
      params: { path: { cluster_id: id }, query: { scope: "cluster", resolution: "1h", from } }, signal })) });
  return { ...resultOf(query), reload: () => void query.refetch() };
}

/** POST /api/v1/clusters/{id}:probe: the import checks again, with the held credential. No dry run and no key: it changes nothing. */
export function useProbe() {
  const api = useApi();
  const client = useQueryClient();
  return useWrite((id: string) => api.POST("/api/v1/clusters/{id}:probe", { params: { path: { id } } }), (id) => {
    void client.invalidateQueries({ queryKey: ["clusters"] });
    void client.invalidateQueries({ queryKey: ["cluster", id] });
    void client.invalidateQueries({ queryKey: ["cluster-health", id] });
  });
}

/** POST .../capacity/snapshots:run: the worker takes a snapshot outside its interval. The answer is 202 queued. */
export function useRunSnapshot() {
  const api = useApi();
  return useWrite((id: string) => api.POST("/api/v1/clusters/{cluster_id}/capacity/snapshots:run", { params: { path: { cluster_id: id } } }));
}

/** One adoption scan as the person asked for it: the dry run plans every candidate; the send opens what passed, with the key. */
export interface ScanWrite {
  clusterId: string;
  dryRun: boolean;
  namespaces?: string[];
  justification?: string;
  key?: string;
}

/**
 * POST .../adoption:scan. The dry run (dryRun=true, the API's default) sends no body: every candidate, by name. The send names
 * the candidates whose plan passed, with the justification and an Idempotency-Key (adoption:write).
 */
export function useScan() {
  const api = useApi();
  const client = useQueryClient();
  return useWrite((w: ScanWrite) => api.POST("/api/v1/clusters/{cluster_id}/adoption:scan", {
    params: { path: { cluster_id: w.clusterId }, query: { dryRun: w.dryRun }, header: w.key ? { "Idempotency-Key": w.key } : undefined },
    body: w.dryRun ? {} : { namespaces: w.namespaces ?? [], justification: w.justification ?? null }
  }), (w) => {
    if (w.dryRun) return;
    void client.invalidateQueries({ queryKey: ["adoption"] });
    void client.invalidateQueries({ queryKey: ["requests"], refetchType: "none" });
  });
}

/** The five lists of the Access tab, by the path segment of their call. */
export type AccessKind = "clusterroles" | "clusterrolebindings" | "sccs" | "users" | "groups";
export type AccessPage =
  | { kind: "clusterroles"; list: RoleList }
  | { kind: "clusterrolebindings"; list: BindingList }
  | { kind: "sccs"; list: SccList }
  | { kind: "users"; list: UserList }
  | { kind: "groups"; list: GroupList };

/** One page of one list of the Access tab, with the text and the cursor as its key; the last page stays while the next loads. */
export function useAccessList(clusterId: string, kind: AccessKind, q: string, cursor: string | null, enabled = true): Result<AccessPage> & { reload: () => void } {
  const api = useApi();
  const query = useQuery({
    queryKey: ["access", clusterId, kind, q, cursor], enabled: enabled && clusterId !== "", placeholderData: keepPreviousData,
    queryFn: async ({ signal }): Promise<AccessPage> => {
      const params = { params: { path: { cluster_id: clusterId }, query: { q, ...(cursor ? { cursor } : {}) } }, signal };
      switch (kind) {
        case "clusterroles": return { kind, list: read(await api.GET("/api/v1/clusters/{cluster_id}/clusterroles", params)) };
        case "clusterrolebindings": return { kind, list: read(await api.GET("/api/v1/clusters/{cluster_id}/clusterrolebindings", params)) };
        case "sccs": return { kind, list: read(await api.GET("/api/v1/clusters/{cluster_id}/sccs", params)) };
        case "users": return { kind, list: read(await api.GET("/api/v1/clusters/{cluster_id}/users", params)) };
        case "groups": return { kind, list: read(await api.GET("/api/v1/clusters/{cluster_id}/groups", params)) };
      }
    }
  });
  return { ...resultOf(query), reload: () => void query.refetch() };
}

export type SubjectKind = "User" | "Group";

/** GET .../users/{name} or .../groups/{name}: one subject. A 404 object-not-found says the cluster has no such object. */
export function useSubject(clusterId: string, kind: SubjectKind, name: string, enabled = true): Result<{ user?: UserRead["user"]; group?: GroupRead["group"] }> & { reload: () => void } {
  const api = useApi();
  const query = useQuery({
    queryKey: ["subject", clusterId, kind, name], enabled: enabled && clusterId !== "" && name !== "",
    queryFn: async ({ signal }) => {
      const params = { params: { path: { cluster_id: clusterId, name } }, signal };
      return kind === "User" ? { user: read(await api.GET("/api/v1/clusters/{cluster_id}/users/{name}", params)).user }
        : { group: read(await api.GET("/api/v1/clusters/{cluster_id}/groups/{name}", params)).group };
    }
  });
  return { ...resultOf(query), reload: () => void query.refetch() };
}

/** GET .../users/{name}/bindings or .../groups/{name}/bindings: every grant that reaches the subject, with its path. */
export function useSubjectGrants(clusterId: string, kind: SubjectKind, name: string, cursor: string | null, enabled = true): Result<AccessGrantList> & { reload: () => void } {
  const api = useApi();
  const query = useQuery({
    queryKey: ["grants", clusterId, kind, name, cursor], enabled: enabled && clusterId !== "" && name !== "", placeholderData: keepPreviousData,
    queryFn: async ({ signal }) => {
      const params = { params: { path: { cluster_id: clusterId, name }, query: cursor ? { cursor } : {} }, signal };
      return read(kind === "User" ? await api.GET("/api/v1/clusters/{cluster_id}/users/{name}/bindings", params)
        : await api.GET("/api/v1/clusters/{cluster_id}/groups/{name}/bindings", params));
    }
  });
  return { ...resultOf(query), reload: () => void query.refetch() };
}

/** GET /api/v1/directory/users?q=: up to ten people, from two characters (the API refuses fewer with 422). */
export function useDirectorySearch(q: string): Result<DirectoryUsers> & { reload: () => void } {
  const api = useApi();
  const query = useQuery({
    queryKey: ["directory", q], enabled: q.length >= 2, placeholderData: keepPreviousData,
    queryFn: async ({ signal }) => read(await api.GET("/api/v1/directory/users", { params: { query: { q } }, signal }))
  });
  return { ...resultOf(query), reload: () => void query.refetch() };
}

/** GET /api/v1/directory/users/{username}: the person picked; the employee ID is in the answer to an operator only. */
export function useDirectoryUser(username: string): Result<DirectoryUser> & { reload: () => void } {
  const api = useApi();
  const query = useQuery({
    queryKey: ["directory-user", username], enabled: username !== "",
    queryFn: async ({ signal }) => read(await api.GET("/api/v1/directory/users/{username}", { params: { path: { username } }, signal }))
  });
  return { ...resultOf(query), reload: () => void query.refetch() };
}
