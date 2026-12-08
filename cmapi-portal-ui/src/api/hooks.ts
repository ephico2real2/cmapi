// One typed hook for each endpoint that the portal reads. Server data lives in TanStack Query, not in component state.
import { hashKey, keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import type { UseQueryResult } from "@tanstack/react-query";
import { createContext, useContext, useRef, useState } from "react";
import type { Api } from "./client";
import { fieldsOf, RulesUnreadable } from "../portal/metadataForm";
import type { MetaForm } from "../portal/metadataForm";
import { ApiProblem, problemOf } from "./problem";
import type { ProblemItem } from "./problem";
import type { components, operations } from "./schema.generated";

export type Me = components["schemas"]["Me"];
export type RequestPage = components["schemas"]["RequestPage"];
export type ChangeRequest = components["schemas"]["ChangeRequest"];
export type RequestsQuery = NonNullable<operations["requests_list_requests"]["parameters"]["query"]>;
export type TierCatalog = components["schemas"]["TierCatalogView"];
export type ClusterList = components["schemas"]["ClusterList"];
export type Cluster = components["schemas"]["ClusterView"];
export type Plan = components["schemas"]["PlanView"];
export type NamespaceCreate = components["schemas"]["NamespaceCreate"];
/**
 * A create as the New namespace form builds it. Its labels and annotations are the instance's keys, read from
 * GET /api/v1/metadata-keys (#336); the committed contract types the reference file's keys (cmapi.net/team required), so a
 * body of another instance's keys is not a NamespaceCreate to the compiler. contractBody is the one place that says so.
 */
export type CreateBody = Omit<NamespaceCreate, "labels" | "annotations"> & { labels: Record<string, string>; annotations: Record<string, string> };
const contractBody = (body: CreateBody): NamespaceCreate => body as NamespaceCreate;
export type RequestEvents = components["schemas"]["RequestEvents"];
export type RequestEvent = components["schemas"]["RequestEvent"];
export type QuotaPage = components["schemas"]["QuotaPage"];
export type QuotaRow = components["schemas"]["QuotaRow"];
export type QuotasQuery = NonNullable<operations["quotas_quotas"]["parameters"]["query"]>;
export type ExportQuery = NonNullable<operations["quotas_export"]["parameters"]["query"]>;
export type Suggestion = components["schemas"]["Suggestion"];
export type NamespaceView = components["schemas"]["NamespaceView"];
export type NamespaceList = components["schemas"]["NamespaceList"];
export type NamespaceListQuery = NonNullable<operations["namespaces_list_namespaces"]["parameters"]["query"]>;
export type NamespacePatch = components["schemas"]["NamespacePatch"];
export type MetadataPatch = components["schemas"]["MetadataPatch"];
export type QuotaView = components["schemas"]["QuotaView"];
export type QuotaPatch = components["schemas"]["QuotaPatch"];
export type ExpirationView = components["schemas"]["ExpirationView"];
export type KpiView = components["schemas"]["KpiView"];
export type ExpirationPage = components["schemas"]["ExpirationPage"];
export type ExpirationRow = components["schemas"]["ExpirationRow"];
export type ExpirationsQuery = NonNullable<operations["expiration_expirations"]["parameters"]["query"]>;
export type PolicyResultPage = components["schemas"]["PolicyResultPage"];
export type PolicyCluster = components["schemas"]["PolicyCluster"];
export type PolicySummary = components["schemas"]["PolicySummary"];
export type PolicyResultRow = components["schemas"]["PolicyResultRow"];
export type PolicyResultsQuery = NonNullable<operations["policies_results"]["parameters"]["query"]>;
export type RejectionPage = components["schemas"]["RejectionPage"];
export type Rejection = components["schemas"]["Rejection"];
export type RejectionsQuery = NonNullable<operations["policies_rejections"]["parameters"]["query"]>;
export type CapacityPage = components["schemas"]["CapacityPage"];
export type CapacityCluster = components["schemas"]["CapacityCluster"];
export type CapacityGroup = components["schemas"]["CapacityGroup"];
export type CapacityResource = components["schemas"]["CapacityResource"];
export type PlacementRequest = components["schemas"]["PlacementRequest"];
export type PlacementResult = components["schemas"]["PlacementResult"];
export type PlacementRanked = components["schemas"]["PlacementRanked"];
export type PlacementExcluded = components["schemas"]["PlacementExcluded"];
export type AdoptionList = components["schemas"]["AdoptionList"];
export type AdoptionStanding = components["schemas"]["AdoptionStanding"];
export type AdoptBody = components["schemas"]["AdoptBody"];
export type MissingKey = components["schemas"]["MissingKey"];
export type ServiceAccountList = components["schemas"]["ServiceAccountList"];
export type ServiceAccountView = components["schemas"]["ServiceAccountView"];
export type ServiceAccountCreate = components["schemas"]["ServiceAccountCreate"];
export type GrantCreate = components["schemas"]["GrantCreate"];
export type SccGrantCreate = components["schemas"]["SccGrantCreate"];
export type TokenRequestBody = components["schemas"]["TokenRequestBody"];
export type ServiceAccountToken = components["schemas"]["ServiceAccountToken"];
export type PluginList = components["schemas"]["PluginList"];

/** What a section shows for one read. A 401 is not here: the client signs in again and the section never sees it. */
export type Result<T> =
  | { state: "loading" }
  | { state: "error"; cause: string; code: string }
  | { state: "forbidden"; detail: string }
  | { state: "ok"; data: T; refreshing: boolean };

/**
 * What a section shows for one write, or for a dry run: not sent, sent, refused by the API with its problem, no answer
 * from the network, or done. A refusal (a 4xx) is the API's decision and is shown with its code; it is not retried.
 */
export type Outcome<T> =
  | { state: "idle" }
  | { state: "sending" }
  | { state: "refused"; status: number; code: string; detail: string; errors: ProblemItem[] }
  | { state: "error"; cause: string; code: string }
  | { state: "ok"; data: T };

const ApiContext = createContext<Api | null>(null);
export const ApiProvider = ApiContext.Provider;

// useApi, resultOf, outcomeOf, planOutcomeOf and useOneAtATime are shared with the hook modules of src/api/hooks/ (admin.ts, #26).
export function useApi(): Api {
  const api = useContext(ApiContext);
  if (!api) throw new Error("No API client: the component is outside ApiProvider.");
  return api;
}

export function resultOf<T>(query: { data: T | undefined; error: unknown; isPlaceholderData: boolean }): Result<T> {
  const { error } = query;
  if (error instanceof ApiProblem) {
    return error.status === 403 ? { state: "forbidden", detail: error.detail } : { state: "error", cause: error.detail, code: error.code };
  }
  if (error) return { state: "error", cause: "The network did not answer.", code: "network" };
  if (query.data === undefined) return { state: "loading" };
  // A paused fetch also retains the old page and its cursors until the new answer arrives.
  return { state: "ok", data: query.data, refreshing: query.isPlaceholderData };
}

export function outcomeOf<T>(run: { isPending: boolean; isIdle: boolean; error: unknown; data: T | undefined }): Outcome<T> {
  const { error } = run;
  if (error instanceof ApiProblem) {
    // A 5xx says that the API could not answer, not that it refused: the person may send the same call again.
    return error.status >= 500 ? { state: "error", cause: error.detail, code: error.code } : { state: "refused", status: error.status, code: error.code, detail: error.detail, errors: error.errors };
  }
  if (error) return { state: "error", cause: "The network did not answer.", code: "network" };
  if (run.data !== undefined) return { state: "ok", data: run.data };
  return run.isIdle ? { state: "idle" } : run.isPending ? { state: "sending" } : { state: "idle" };
}

/**
 * A dry run as a page shows it, and how its Check asks again. `offline`: the browser is offline, so the check is held, not
 * sent, and is sent once when the browser is online again; until then it has no answer (#1013, #1016).
 */
export type PlanOutcome = Outcome<Plan> & { offline: boolean; reload: () => void };

/**
 * The Query options of every dry run, in one place so that none drifts from the others (useExpiryPlan had kept the client's
 * defaults, #1016).
 * - `staleTime: 0` and `gcTime: 0`: each Check asks the server again, also for a write checked before, since Git, capacity, the
 *   lock and the approval rules move (#527).
 * - `refetchOnReconnect: false`: only a Check asks. A check held offline is still sent once when the browser is online again,
 *   for that is not a refetch: "Paused queries will then continue to run once you re-gain network connection. This is
 *   independent of `refetchOnReconnect` ..., because it is not a `refetch`, but rather a `continue`" (TanStack Query v5,
 *   Network Mode). With the default, a stale plan on the page was asked again by itself on reconnect, beside the Check that
 *   waited, so one Check sent two dry runs (#1016).
 */
export const DRY_RUN = { staleTime: 0, gcTime: 0, refetchOnReconnect: false } as const;

/**
 * The one reading of a dry run's query, shared by every dry-run hook, so that none of them takes the answer to an earlier check
 * for this one (#1016). Each dry run is a read for Query, keyed on its write, and a Check of the same write asks again with
 * refetch. Query keeps the last answer in `data` while it asks again, so `data` and `error` are this check's only once the fetch
 * is idle: in flight it is "fetching", and offline it is "paused", not sent until the browser is online again. TanStack Query
 * v5, Queries, FetchStatus: "The `fetchStatus` gives information about the `queryFn`: Is it running or not?"; Network Mode:
 * "`paused`: The query is not executing - it is `paused` until you have connection again"
 * (https://tanstack.com/query/v5/docs/framework/react/guides/network-mode). `asked` false: nothing is planned yet.
 */
export function planOutcomeOf(query: Pick<UseQueryResult<Plan>, "fetchStatus" | "error" | "data" | "refetch">, asked: boolean): PlanOutcome {
  if (!asked) return { state: "idle", offline: false, reload: () => undefined };
  const reload = () => void query.refetch();
  if (query.fetchStatus === "paused") return { state: "idle", offline: true, reload };
  if (query.fetchStatus === "fetching") return { state: "sending", offline: false, reload };
  return { ...outcomeOf({ isPending: false, isIdle: false, error: query.error, data: query.data }), offline: false, reload };
}

/**
 * Whether a Check asks the very dry run that its page observes, by Query's own identity of a key: its default queryKeyHashFn,
 * hashKey, for which "Query Keys are hashed deterministically", whatever the order of an object's keys (TanStack Query v5, Query
 * Keys). A Check of that dry run changes no key, and Query sends nothing for a key that does not change, so the page asks again
 * with its outcome's `reload`. Two forms can make one write ("4" and "4 " of a trimmed quantity), so a page decides this by the
 * write, never by its form (#1016).
 */
export const sameDryRun = (a: unknown, b: unknown): boolean => hashKey([a]) === hashKey([b]);

/** The states in which a request is not finished: the list contract's `state=open` (GET /api/v1/requests). */
export const OPEN_STATES: ReadonlySet<ChangeRequest["status"]> = new Set([
  "pending_approval", "approved", "pr_open", "applied", "merge_failed", "merged", "awaiting_prune", "sync_failed"
]);
/** How often an open request is read again, so that the Workflow tab follows it to its end. */
const FOLLOW_MS = 5000;

/**
 * One write at a time: a second call while the first is in flight gets the first one's promise and sends nothing. The
 * hook's "sending" state reaches React only a task after the call (TanStack Query notifies on a timer), so a double click
 * would otherwise send two writes before any button is disabled.
 */
export function useOneAtATime<A, T>(run: (args: A) => Promise<T>): (args: A) => Promise<T> {
  const inFlight = useRef<Promise<T> | null>(null);
  return (args) => inFlight.current ?? (inFlight.current = run(args).finally(() => { inFlight.current = null; }));
}

/**
 * One write in flight for each target, across the dialogs that send it. useOneAtATime holds one hook; a dialog closed while
 * its call is in flight unmounts its hook, and the same write confirmed from the dialog opened again must wait for that
 * answer instead of sending the write a second time: :cancel, :retry, :revert and prune:confirm take no Idempotency-Key, and a
 * delete from another dialog carries another key, so the API could not tell the second call from a new one.
 */
const writesInFlight = new Map<string, Promise<unknown>>();
function oneInFlight<T>(target: string, send: () => Promise<T>): Promise<T> {
  const running = writesInFlight.get(target);
  if (running) return running as Promise<T>;
  const call = send().finally(() => writesInFlight.delete(target));
  writesInFlight.set(target, call);
  return call;
}

/** GET /api/v1/me: who the caller is and what the roles permit. The portal takes each permission from here. */
export function useMe(): Result<Me> & { reload: () => void } {
  const api = useApi();
  const query = useQuery({
    queryKey: ["me"],
    queryFn: async ({ signal }) => {
      const { data, error, response } = await api.GET("/api/v1/me", { signal });
      if (!data) throw problemOf(response, error);
      return data;
    }
  });
  return { ...resultOf(query), reload: () => void query.refetch() };
}

/** GET /api/v1/requests: one query for each page, with its filters and its cursor as the key. */
export function useRequests(params: RequestsQuery): Result<RequestPage> & { reload: () => void } {
  const api = useApi();
  const query = useQuery({
    queryKey: ["requests", params],
    queryFn: async ({ signal }) => {
      const { data, error, response } = await api.GET("/api/v1/requests", { params: { query: params }, signal });
      if (!data) throw problemOf(response, error);
      return data;
    },
    // The rows of the last page stay while the next page loads.
    placeholderData: keepPreviousData
  });
  return { ...resultOf(query), reload: () => void query.refetch() };
}

/**
 * The pending request an emailed link names, when the first page of the Approvals tab does not hold it (#236; Codex's review of
 * PR #1001): the same `approver=me` filter, narrowed by `q` to the request ID, read page by page until the request or the last
 * page. `null`: the request is not waiting for the caller's approval. Off while `requestId` is null.
 */
export function useLinkedPendingApproval(requestId: string | null): Result<ChangeRequest | null> & { reload: () => void } {
  const api = useApi();
  const query = useQuery({
    queryKey: ["requests", "linked-pending", requestId],
    enabled: requestId !== null,
    queryFn: async ({ signal }): Promise<ChangeRequest | null> => {
      const params: RequestsQuery = { status: "pending_approval", approver: "me", q: requestId ?? "" };
      for (;;) {
        const { data, error, response } = await api.GET("/api/v1/requests", { params: { query: params }, signal });
        if (!data) throw problemOf(response, error);
        const match = data.items.find((r) => r.requestId === requestId);
        if (match || !data.page.nextCursor) return match ?? null;
        params.cursor = data.page.nextCursor;
      }
    }
  });
  return { ...resultOf(query), reload: () => void query.refetch() };
}

/** GET /api/v1/tiers for one environment: the tiers that the New namespace tab offers. */
export function useTiers(environment: string): Result<TierCatalog> & { reload: () => void } {
  const api = useApi();
  const query = useQuery({
    queryKey: ["tiers", environment],
    enabled: environment !== "",
    queryFn: async ({ signal }) => {
      const { data, error, response } = await api.GET("/api/v1/tiers", { params: { query: { environment } }, signal });
      if (!data) throw problemOf(response, error);
      return data;
    }
  });
  return { ...resultOf(query), reload: () => void query.refetch() };
}

/** GET /api/v1/clusters: the clusters of this instance, with their environment and whether they take writes. */
export function useClusters(): Result<ClusterList> & { reload: () => void } {
  const api = useApi();
  const query = useQuery({
    queryKey: ["clusters"],
    queryFn: async ({ signal }) => {
      const { data, error, response } = await api.GET("/api/v1/clusters", { signal });
      if (!data) throw problemOf(response, error);
      return data;
    }
  });
  return { ...resultOf(query), reload: () => void query.refetch() };
}

/** The rules of the New namespace form's labels and annotations, as the form reads them, and the answer they came from. */
export interface MetadataRules {
  form: MetaForm;
  /** The answer as text: two answers with the same text are the same rules. */
  fingerprint: string;
}

/**
 * GET /api/v1/metadata-keys (#336): this instance's metadata-keys.yaml as the schema of a new namespace's labels and
 * annotations. The API sends a strong ETag with `private, no-cache`, so each read is a revalidation that answers 304 when
 * nothing changed: read again at each opening of the tab and when the window has the focus again, so rules that changed
 * while the form was open (a config change restarts the pods) reach it. An answer of another shape is the error state.
 */
export function useMetadataKeys(): Result<MetadataRules> & { reload: () => void } {
  const api = useApi();
  const query = useQuery({
    queryKey: ["metadata-keys"],
    staleTime: 0,
    refetchOnWindowFocus: true,
    queryFn: async ({ signal }) => {
      const { data, error, response } = await api.GET("/api/v1/metadata-keys", { signal });
      if (!data) throw problemOf(response, error);
      try {
        return { form: fieldsOf(data), fingerprint: JSON.stringify(data) };
      } catch (e) {
        if (e instanceof RulesUnreadable) throw new ApiProblem({ status: response.status, code: "metadata-rules-unreadable", detail: e.message });
        throw e;
      }
    }
  });
  return { ...resultOf(query), reload: () => void query.refetch() };
}

/**
 * POST /api/v1/clusters/{cluster_id}/namespaces?dryRun=true: the plan, the capacity check and the approval that would
 * apply. It writes nothing, so it is a read for Query, keyed on the body: the same form asks once. `body` null asks nothing.
 */
export function usePlan(clusterId: string, body: CreateBody | null): PlanOutcome {
  const api = useApi();
  const query = useQuery({
    queryKey: ["plan", clusterId, body],
    // Every dry run must ask the server again, even when returning to a previously checked draft.
    ...DRY_RUN,
    enabled: body !== null,
    queryFn: async ({ signal }) => {
      const { data, error, response } = await api.POST("/api/v1/clusters/{cluster_id}/namespaces", {
        params: { path: { cluster_id: clusterId }, query: { dryRun: true } }, body: contractBody(body!), signal
      });
      if (!data) throw problemOf(response, error);
      // The dry run answers 200 with a plan. A 202 here would be a written request: the API broke its contract.
      if (response.status !== 200) throw new ApiProblem({ status: 500, code: "not-a-plan", detail: `The dry run answered ${response.status}, not 200.` });
      return data as Plan;
    }
  });
  return planOutcomeOf(query, body !== null);
}

/**
 * POST /api/v1/clusters/{cluster_id}/namespaces: submits the request. The caller gives the Idempotency-Key, one for each
 * opening of the form (#282): sending again after a refusal or a lost answer reuses it, so the API never makes two requests.
 */
export function useSubmitNamespace(): Outcome<ChangeRequest> & { submit: (clusterId: string, body: CreateBody, key: string) => Promise<ChangeRequest> } {
  const api = useApi();
  const client = useQueryClient();
  const mutation = useMutation({
    mutationFn: async ({ clusterId, body, key }: { clusterId: string; body: CreateBody; key: string }) => {
      const { data, error, response } = await api.POST("/api/v1/clusters/{cluster_id}/namespaces", {
        params: { path: { cluster_id: clusterId }, header: { "Idempotency-Key": key } }, body: contractBody(body)
      });
      if (!data) throw problemOf(response, error);
      return data as ChangeRequest;
    },
    // The new request belongs in each list of requests, so each is read again when it is next shown.
    onSuccess: () => client.invalidateQueries({ queryKey: ["requests"] })
  });
  const send = useOneAtATime(mutation.mutateAsync);
  return { ...outcomeOf(mutation), submit: (clusterId, body, key) => send({ clusterId, body, key }) };
}

/** GET /api/v1/requests/{request_id}: the request, its approval ledger and its PR. An open request is read again until it ends. */
export function useRequest(requestId: string | undefined): Result<ChangeRequest> & { reload: () => void } {
  const api = useApi();
  const query = useQuery({
    queryKey: ["request", requestId],
    enabled: requestId !== undefined,
    queryFn: ({ signal }) => readRequest(api, requestId!, signal),
    refetchInterval: (q) => (q.state.data && OPEN_STATES.has(q.state.data.status) ? FOLLOW_MS : false)
  });
  return { ...resultOf(query), reload: () => void query.refetch() };
}

async function readRequest(api: Api, requestId: string, signal: AbortSignal): Promise<ChangeRequest> {
  const { data, error, response } = await api.GET("/api/v1/requests/{request_id}", { params: { path: { request_id: requestId } }, signal });
  if (!data) throw problemOf(response, error);
  return data;
}

/**
 * GET /api/v1/requests/{request_id} once, from the moment the view asks (`requestId` set): the state after an answer. Its
 * own query, kept by no one after the view (gcTime 0), so it never shows the request as the cache held it before the
 * answer: useRequest's cached read is from before the call until its read again ends.
 */
export function useRequestNow(requestId: string | undefined): Result<ChangeRequest> {
  const api = useApi();
  const query = useQuery({
    queryKey: ["request", requestId, "now"],
    enabled: requestId !== undefined,
    gcTime: 0,
    queryFn: ({ signal }) => readRequest(api, requestId!, signal)
  });
  return resultOf(query);
}

/** GET /api/v1/requests/{request_id}/events: every state change, oldest first. The Workflow tab's steps. */
export function useEvents(requestId: string | undefined): Result<RequestEvents> & { reload: () => void } {
  const api = useApi();
  const query = useQuery({
    queryKey: ["events", requestId],
    enabled: requestId !== undefined,
    queryFn: async ({ signal }) => {
      const { data, error, response } = await api.GET("/api/v1/requests/{request_id}/events", { params: { path: { request_id: requestId! } }, signal });
      if (!data) throw problemOf(response, error);
      return data;
    },
    refetchInterval: (q) => (q.state.data && OPEN_STATES.has(q.state.data.status) ? FOLLOW_MS : false)
  });
  return { ...resultOf(query), reload: () => void query.refetch() };
}

/** After a decision: the request and the lists are stale. They are read again when shown next, not now, so the card stays. */
function useDecided() {
  const client = useQueryClient();
  return (requestId: string) => {
    void client.invalidateQueries({ queryKey: ["requests"], refetchType: "none" });
    void client.invalidateQueries({ queryKey: ["request", requestId] });
    void client.invalidateQueries({ queryKey: ["events", requestId] });
  };
}

/** POST /api/v1/requests/{request_id}:approve. The API decides who may approve; a refusal comes back with its code. */
export function useApprove(): Outcome<ChangeRequest> & { approve: (requestId: string) => Promise<ChangeRequest> } {
  const api = useApi();
  const decided = useDecided();
  const mutation = useMutation({
    mutationFn: async (requestId: string) => {
      const { data, error, response } = await api.POST("/api/v1/requests/{request_id}:approve", { params: { path: { request_id: requestId } }, body: { comment: "" } });
      if (!data) throw problemOf(response, error);
      return data;
    },
    onSuccess: (_, requestId) => decided(requestId)
  });
  const send = useOneAtATime(mutation.mutateAsync);
  return { ...outcomeOf(mutation), approve: (requestId) => send(requestId) };
}

/** POST /api/v1/requests/{request_id}:reject, with the reason that the requester sees. */
export function useReject(): Outcome<ChangeRequest> & { reject: (requestId: string, comment: string) => Promise<ChangeRequest> } {
  const api = useApi();
  const decided = useDecided();
  const mutation = useMutation({
    mutationFn: async ({ requestId, comment }: { requestId: string; comment: string }) => {
      const { data, error, response } = await api.POST("/api/v1/requests/{request_id}:reject", { params: { path: { request_id: requestId } }, body: { comment } });
      if (!data) throw problemOf(response, error);
      return data;
    },
    onSuccess: (_, { requestId }) => decided(requestId)
  });
  const send = useOneAtATime(mutation.mutateAsync);
  return { ...outcomeOf(mutation), reject: (requestId, comment) => send({ requestId, comment }) };
}

/**
 * A page of GET /api/v1/quotas with the query that asked for it. The API's page does not say its sort, and while the next
 * page loads Query shows this one in its place (keepPreviousData), so what the page says of its rows comes from `asked`,
 * never from the query just sent (#392).
 */
export type AskedQuotaPage = QuotaPage & { asked: QuotasQuery };

/** GET /api/v1/quotas: one query for each page, with its filters, its sort and its cursor as the key. */
export function useQuotas(params: QuotasQuery): Result<AskedQuotaPage> & { reload: () => void } {
  const api = useApi();
  const query = useQuery({
    queryKey: ["quotas", params],
    queryFn: async ({ signal }) => {
      const { data, error, response } = await api.GET("/api/v1/quotas", { params: { query: params }, signal });
      if (!data) throw problemOf(response, error);
      return { ...data, asked: params };
    },
    // The rows of the last page stay while the next page loads.
    placeholderData: keepPreviousData
  });
  return { ...resultOf(query), reload: () => void query.refetch() };
}

/** The API answers fewer than two characters with no match (GET /api/v1/quotas:suggest), so the portal does not ask. */
export const SUGGEST_MIN = 2;

/**
 * GET /api/v1/quotas:suggest: the type-ahead's matches for one text. A new text is a new query; Query cancels the call that
 * it replaces through the signal, so a slow answer for an old text never shows.
 */
export function useSuggest(text: string): Result<Suggestion[]> {
  const api = useApi();
  const q = text.trim();
  const query = useQuery({
    queryKey: ["quotas:suggest", q],
    enabled: q.length >= SUGGEST_MIN,
    queryFn: async ({ signal }) => {
      const { data, error, response } = await api.GET("/api/v1/quotas:suggest", { params: { query: { q } }, signal });
      if (!data) throw problemOf(response, error);
      return data.items;
    }
  });
  if (q.length < SUGGEST_MIN) return { state: "ok", data: [], refreshing: false };
  return resultOf(query);
}

/** A problem from a body that was read as text: the export answers text/csv, and a refusal application/problem+json. */
function problemOfText(response: Response, text: unknown): ApiProblem {
  try {
    return problemOf(response, typeof text === "string" ? JSON.parse(text) : text);
  } catch {
    return problemOf(response, null);
  }
}

/**
 * GET /api/v1/quotas:export: every row of the filters, as CSV. The API records each export in the audit log, so it is an
 * action of the person, sent once for each click, not a read that Query caches and sends again by itself.
 */
export function useExport(): Outcome<string> & { run: (params: ExportQuery) => Promise<string>; reset: () => void } {
  const api = useApi();
  const mutation = useMutation({
    mutationFn: async (params: ExportQuery) => {
      const { data, error, response } = await api.GET("/api/v1/quotas:export", { params: { query: params }, parseAs: "text" });
      if (!response.ok || typeof data !== "string") throw problemOfText(response, error);
      return data;
    }
  });
  const send = useOneAtATime(mutation.mutateAsync);
  return { ...outcomeOf(mutation), run: (params) => send(params), reset: mutation.reset };
}

/**
 * GET /api/v1/clusters/{cluster_id}/namespaces/{ns}: the namespace and its etag, the If-Match of a change. `readAgain` is
 * `reload` for a caller that needs the answer itself (#1008): a fresh read, which replaces one in flight, resolving with what
 * it read or rejecting with its error (throwOnError).
 */
export function useNamespace(clusterId: string, ns: string): Result<NamespaceView> & { reload: () => void; readAgain: () => Promise<NamespaceView> } {
  const api = useApi();
  const query = useQuery({
    queryKey: ["namespace", clusterId, ns],
    enabled: clusterId !== "" && ns !== "",
    queryFn: async ({ signal }) => {
      const { data, error, response } = await api.GET("/api/v1/clusters/{cluster_id}/namespaces/{ns}", { params: { path: { cluster_id: clusterId, ns } }, signal });
      if (!data) throw problemOf(response, error);
      return data;
    }
  });
  return { ...resultOf(query), reload: () => void query.refetch(),
    readAgain: () => query.refetch({ throwOnError: true }).then((r) => r.data ?? Promise.reject(r.error)) };
}

/**
 * GET /api/v1/clusters/{cluster_id}/namespaces/{ns}/quota (story #22): the namespace's ResourceQuota in Git and on the cluster,
 * with the ETag that a change of it sends as If-Match. The Quotas detail reads it, as the mockup's footnote names it.
 */
export function useQuota(clusterId: string, ns: string): Result<QuotaView> & { reload: () => void } {
  const api = useApi();
  const query = useQuery({
    queryKey: ["quota", clusterId, ns],
    enabled: clusterId !== "" && ns !== "",
    queryFn: async ({ signal }) => {
      const { data, error, response } = await api.GET("/api/v1/clusters/{cluster_id}/namespaces/{ns}/quota", { params: { path: { cluster_id: clusterId, ns } }, signal });
      if (!data) throw problemOf(response, error);
      return data;
    }
  });
  return { ...resultOf(query), reload: () => void query.refetch() };
}

/**
 * GET /api/v1/clusters/{cluster_id}/namespaces/{ns}/expiration (story #25): the date in Git that the expiry writes act on, its
 * notices and the ETag that they send as If-Match. The Expiration detail reads it, as the mockup's footnote names it.
 */
export function useExpiration(clusterId: string, ns: string): Result<ExpirationView> & { reload: () => void } {
  const api = useApi();
  const query = useQuery({
    queryKey: ["expiration", clusterId, ns],
    enabled: clusterId !== "" && ns !== "",
    queryFn: async ({ signal }) => {
      const { data, error, response } = await api.GET("/api/v1/clusters/{cluster_id}/namespaces/{ns}/expiration", { params: { path: { cluster_id: clusterId, ns } }, signal });
      if (!data) throw problemOf(response, error);
      return data;
    }
  });
  return { ...resultOf(query), reload: () => void query.refetch() };
}

/**
 * GET /api/v1/clusters/{cluster_id}/namespaces with the lookup's parameters (#481 design section 4.4): the Namespaces tab's
 * mnemonic chips and its type-ahead. A new text is a new query; Query cancels the call that it replaces through the signal,
 * so a slow answer for an old text never shows. An empty cluster asks nothing.
 */
export function useNamespaceList(clusterId: string, params: NamespaceListQuery, enabled = true): Result<NamespaceList> & { reload: () => void } {
  const api = useApi();
  const query = useQuery({
    queryKey: ["namespaces", clusterId, params],
    enabled: enabled && clusterId !== "",
    queryFn: async ({ signal }) => {
      const { data, error, response } = await api.GET("/api/v1/clusters/{cluster_id}/namespaces", { params: { path: { cluster_id: clusterId }, query: params }, signal });
      if (!data) throw problemOf(response, error);
      return data;
    }
  });
  return { ...resultOf(query), reload: () => void query.refetch() };
}

/**
 * One change of a namespace as the person planned it: where, the etag it was read at, and the body, which names its route.
 * - The namespace's own PATCH (no target): a tier, a quota or limits, with or without labels and annotations.
 * - `target: "quota"`, the PATCH of its quota (stories #22 and #25): custom sizes, which put the namespace on the tier that
 *   they equal, as the mockup's size hint says.
 * - `target: "metadata"`, the PATCH of its labels and annotations (#930): the body is a merge patch of those two maps only
 *   (MetadataPatch takes no other field), and its request names the metadata plugin, which approval-rules.yaml can match
 *   (`team-metadata` in the reference rules). The namespace PATCH of the same maps names the namespaces plugin, which
 *   `team-metadata` does not match.
 */
export type PlannedChange =
  | { clusterId: string; ns: string; etag: string; target?: "namespace"; body: NamespacePatch }
  | { clusterId: string; ns: string; etag: string; target: "quota"; body: QuotaPatch }
  | { clusterId: string; ns: string; etag: string; target: "metadata"; body: MetadataPatch };

/** An etag as If-Match sends it: a quoted entity tag (RFC 9110, section 8.8.3). The API gives it unquoted in the body. */
const ifMatchOf = (etag: string): string => (etag.startsWith("\"") ? etag : `"${etag}"`);

/** The PATCH of one planned change, as a dry run or as the write: If-Match always, the Idempotency-Key on the write only. */
async function patchOf(api: Api, change: PlannedChange, opts: { dryRun?: true; key?: string; signal?: AbortSignal }) {
  const path = { cluster_id: change.clusterId, ns: change.ns };
  const header = { "If-Match": ifMatchOf(change.etag), ...(opts.key ? { "Idempotency-Key": opts.key } : {}) };
  const query = opts.dryRun ? { dryRun: true } : undefined;
  const init = { params: { path, query, header }, signal: opts.signal };
  switch (change.target) {
    case "quota": return api.PATCH("/api/v1/clusters/{cluster_id}/namespaces/{ns}/quota", { ...init, body: change.body });
    case "metadata": return api.PATCH("/api/v1/clusters/{cluster_id}/namespaces/{ns}/metadata", { ...init, body: change.body });
    default: return api.PATCH("/api/v1/clusters/{cluster_id}/namespaces/{ns}", { ...init, body: change.body });
  }
}

/**
 * The dry run of a planned change (`?dryRun=true` on its route): the plan, its capacity check and the approval that would
 * apply. It writes nothing and needs no Idempotency-Key, so it is a read for Query, keyed on the change.
 */
export function usePatchPlan(change: PlannedChange | null): PlanOutcome {
  const api = useApi();
  const query = useQuery({
    queryKey: ["patch-plan", change],
    // Every dry run asks the server again, also for a change that was checked before (#527): Git, capacity and the lock move.
    ...DRY_RUN,
    enabled: change !== null,
    queryFn: async ({ signal }) => {
      const { data, error, response } = await patchOf(api, change!, { dryRun: true, signal });
      if (!data) throw problemOf(response, error);
      // The dry run answers 200 with a plan. A 202 here would be a written request: the API broke its contract.
      if (response.status !== 200) throw new ApiProblem({ status: 500, code: "not-a-plan", detail: `The dry run answered ${response.status}, not 200.` });
      return data as Plan;
    }
  });
  return planOutcomeOf(query, change !== null);
}

/**
 * Submits the change that was planned, on its route (patchOf), with the etag that it was planned at as If-Match and the
 * caller's Idempotency-Key. The namespace and the quota list are stale after it.
 */
export function useSubmitPatch(): Outcome<ChangeRequest> & { submit: (change: PlannedChange, key: string) => Promise<ChangeRequest> } {
  const api = useApi();
  const client = useQueryClient();
  const mutation = useMutation({
    mutationFn: async ({ change, key }: { change: PlannedChange; key: string }) => {
      const { data, error, response } = await patchOf(api, change, { key });
      if (!data) throw problemOf(response, error);
      return data as ChangeRequest;
    },
    // Read again when shown next, not now: the form keeps its answer on the page, as the mockup's does.
    onSuccess: (_, { change }) => {
      void client.invalidateQueries({ queryKey: ["requests"], refetchType: "none" });
      void client.invalidateQueries({ queryKey: ["quotas"], refetchType: "none" });
      void client.invalidateQueries({ queryKey: ["namespace", change.clusterId, change.ns], refetchType: "none" });
      void client.invalidateQueries({ queryKey: ["quota", change.clusterId, change.ns], refetchType: "none" });
    }
  });
  const send = useOneAtATime(mutation.mutateAsync);
  return { ...outcomeOf(mutation), submit: (change, key) => send({ change, key }) };
}

/**
 * GET .../adoption/candidates or .../adoption/skipped (story #26): where each namespace of the cluster stands for adoption,
 * read now from the cluster. An empty cluster asks nothing.
 */
export function useAdoptionList(clusterId: string, which: "candidates" | "skipped", enabled = true): Result<AdoptionList> & { reload: () => void } {
  const api = useApi();
  const query = useQuery({
    queryKey: ["adoption", which, clusterId],
    enabled: enabled && clusterId !== "",
    staleTime: 0,
    queryFn: async ({ signal }) => {
      const params = { params: { path: { cluster_id: clusterId } }, signal };
      const { data, error, response } = which === "candidates"
        ? await api.GET("/api/v1/clusters/{cluster_id}/adoption/candidates", params)
        : await api.GET("/api/v1/clusters/{cluster_id}/adoption/skipped", params);
      if (!data) throw problemOf(response, error);
      return data;
    }
  });
  return { ...resultOf(query), reload: () => void query.refetch() };
}

/**
 * One adoption as the person asked for it: the cluster, the namespace, the justification, and the labels and annotations
 * that it adds, which the namespace lacks (#739).
 */
export interface PlannedAdoption {
  clusterId: string;
  ns: string;
  justification: string;
  labels: Record<string, string>;
  annotations: Record<string, string>;
}

/** The body of :adopt: the maps only when they add a key, so an adoption that adds none is the one the API had before #739. */
const adoptBody = ({ justification, labels, annotations }: PlannedAdoption): AdoptBody => ({
  justification,
  ...(Object.keys(labels).length ? { labels } : {}),
  ...(Object.keys(annotations).length ? { annotations } : {})
});

/**
 * POST .../namespaces/{ns}:adopt?dryRun=true: the plan of an adoption. Each Check asks the server again: the namespace, its
 * objects and the folders of Git move. A refusal (409 namespace-not-adoptable) is the API's decision and is shown as such.
 */
export function useAdoptPlan(adoption: PlannedAdoption | null): PlanOutcome {
  const api = useApi();
  const query = useQuery({
    queryKey: ["adopt-plan", adoption],
    ...DRY_RUN,
    enabled: adoption !== null,
    queryFn: async ({ signal }) => {
      const { clusterId, ns } = adoption!;
      const { data, error, response } = await api.POST("/api/v1/clusters/{cluster_id}/namespaces/{ns}:adopt", {
        params: { path: { cluster_id: clusterId, ns }, query: { dryRun: true } }, body: adoptBody(adoption!), signal
      });
      if (!data) throw problemOf(response, error);
      if (response.status !== 200) throw new ApiProblem({ status: 500, code: "not-a-plan", detail: `The dry run answered ${response.status}, not 200.` });
      return data as Plan;
    }
  });
  return planOutcomeOf(query, adoption !== null);
}

/** POST .../namespaces/{ns}:adopt: submits the adoption with the caller's Idempotency-Key; the lists are stale after it. */
export function useSubmitAdoption(): Outcome<ChangeRequest> & { submit: (adoption: PlannedAdoption, key: string) => Promise<ChangeRequest> } {
  const api = useApi();
  const client = useQueryClient();
  const mutation = useMutation({
    mutationFn: async ({ adoption, key }: { adoption: PlannedAdoption; key: string }) => {
      const { clusterId, ns } = adoption;
      const { data, error, response } = await api.POST("/api/v1/clusters/{cluster_id}/namespaces/{ns}:adopt", {
        params: { path: { cluster_id: clusterId, ns }, header: { "Idempotency-Key": key } }, body: adoptBody(adoption)
      });
      if (!data) throw problemOf(response, error);
      return data as ChangeRequest;
    },
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: ["requests"], refetchType: "none" });
      void client.invalidateQueries({ queryKey: ["adoption"] });
    }
  });
  const send = useOneAtATime(mutation.mutateAsync);
  return { ...outcomeOf(mutation), submit: (adoption, key) => send({ adoption, key }) };
}

/**
 * GET .../namespaces/{ns}/serviceaccounts (stories #23 and #24): each ServiceAccount of the namespace, live and in Git, each
 * with its `grants` and `sccs` from one list of the namespace's RoleBindings (the owner's D1, 2026-12-02: one call), and the
 * namespace's etag, which a removal sends as If-Match. A cluster that cannot be read is 503 `cluster-unreachable`, never an
 * empty list, so the card shows the error state.
 */
export function useServiceAccounts(clusterId: string, ns: string, enabled = true): Result<ServiceAccountList> & { reload: () => void } {
  const api = useApi();
  const query = useQuery({
    queryKey: ["serviceaccounts", clusterId, ns],
    enabled: enabled && clusterId !== "" && ns !== "",
    queryFn: async ({ signal }) => {
      const { data, error, response } = await api.GET("/api/v1/clusters/{cluster_id}/namespaces/{ns}/serviceaccounts", { params: { path: { cluster_id: clusterId, ns } }, signal });
      if (!data) throw problemOf(response, error);
      return data;
    }
  });
  return { ...resultOf(query), reload: () => void query.refetch() };
}

/**
 * GET /api/v1/admin/plugins (clusters:read): the plugins this instance mounts and the environments where plugins.yaml stops
 * one's writes. The Service accounts card reads `sa-tokens` from it, so Issue token is not offered where the API would answer
 * 422 plugin-disabled. A caller who cannot read it is offered the action, and the API decides.
 */
export function usePlugins(enabled = true): Result<PluginList> {
  const api = useApi();
  const query = useQuery({
    queryKey: ["plugins"],
    enabled,
    queryFn: async ({ signal }) => {
      const { data, error, response } = await api.GET("/api/v1/admin/plugins", { signal });
      if (!data) throw problemOf(response, error);
      return data;
    }
  });
  return resultOf(query);
}

/**
 * One ServiceAccount write as the person asked for it (story #23). A create, a role grant and an SCC grant add an object and
 * take no If-Match; a removal (a ServiceAccount, a grant or an SCC grant) sends the namespace's etag that it was read at.
 */
export type PlannedSaWrite =
  | { clusterId: string; ns: string; route: "create"; body: ServiceAccountCreate }
  | { clusterId: string; ns: string; route: "grant"; sa: string; body: GrantCreate }
  | { clusterId: string; ns: string; route: "scc"; sa: string; body: SccGrantCreate }
  | { clusterId: string; ns: string; route: "delete"; sa: string; etag: string }
  | { clusterId: string; ns: string; route: "ungrant"; sa: string; grant: string; etag: string }
  | { clusterId: string; ns: string; route: "unscc"; sa: string; scc: string; etag: string };

/** The call of one ServiceAccount write, as a dry run or as the write: If-Match on a removal, the Idempotency-Key on the write. */
async function saWriteOf(api: Api, w: PlannedSaWrite, opts: { dryRun?: true; key?: string; signal?: AbortSignal }) {
  const query = opts.dryRun ? { dryRun: true } : undefined;
  const key = opts.key ? { "Idempotency-Key": opts.key } : {};
  const ns = { cluster_id: w.clusterId, ns: w.ns };
  switch (w.route) {
    case "create":
      return api.POST("/api/v1/clusters/{cluster_id}/namespaces/{ns}/serviceaccounts", { params: { path: ns, query, header: key }, body: w.body, signal: opts.signal });
    case "grant":
      return api.POST("/api/v1/clusters/{cluster_id}/namespaces/{ns}/serviceaccounts/{sa}/grants", { params: { path: { ...ns, sa: w.sa }, query, header: key }, body: w.body, signal: opts.signal });
    case "scc":
      return api.POST("/api/v1/clusters/{cluster_id}/namespaces/{ns}/serviceaccounts/{sa}/scc", { params: { path: { ...ns, sa: w.sa }, query, header: key }, body: w.body, signal: opts.signal });
    case "delete":
      return api.DELETE("/api/v1/clusters/{cluster_id}/namespaces/{ns}/serviceaccounts/{sa}", { params: { path: { ...ns, sa: w.sa }, query, header: { "If-Match": ifMatchOf(w.etag), ...key } }, signal: opts.signal });
    case "ungrant":
      return api.DELETE("/api/v1/clusters/{cluster_id}/namespaces/{ns}/serviceaccounts/{sa}/grants/{grant}", { params: { path: { ...ns, sa: w.sa, grant: w.grant }, query, header: { "If-Match": ifMatchOf(w.etag), ...key } }, signal: opts.signal });
    case "unscc":
      return api.DELETE("/api/v1/clusters/{cluster_id}/namespaces/{ns}/serviceaccounts/{sa}/scc/{scc}", { params: { path: { ...ns, sa: w.sa, scc: w.scc }, query, header: { "If-Match": ifMatchOf(w.etag), ...key } }, signal: opts.signal });
  }
}

/**
 * The dry run of a ServiceAccount write (`?dryRun=true`): the plan's files, its approval and its etag. It writes nothing and
 * takes no Idempotency-Key, so it is a read for Query, keyed on the write; each Check asks the server again (#527).
 */
export function useSaPlan(w: PlannedSaWrite | null): PlanOutcome {
  const api = useApi();
  const query = useQuery({
    queryKey: ["sa-plan", w],
    ...DRY_RUN,
    enabled: w !== null,
    queryFn: async ({ signal }) => {
      const { data, error, response } = await saWriteOf(api, w!, { dryRun: true, signal });
      if (!data) throw problemOf(response, error);
      // The dry run answers 200 with a plan. A 202 here would be a written request: the API broke its contract.
      if (response.status !== 200) throw new ApiProblem({ status: 500, code: "not-a-plan", detail: `The dry run answered ${response.status}, not 200.` });
      return data as Plan;
    }
  });
  return planOutcomeOf(query, w !== null);
}

/**
 * Submits a ServiceAccount write that was checked, with the caller's Idempotency-Key, and a removal with the etag that its plan
 * was made at. One write at a time. The namespace, its ServiceAccounts and the lists are stale after it.
 */
export function useSubmitSa(): Outcome<ChangeRequest> & { submit: (w: PlannedSaWrite, key: string) => Promise<ChangeRequest>; reset: () => void } {
  const api = useApi();
  const client = useQueryClient();
  const mutation = useMutation({
    mutationFn: async ({ w, key }: { w: PlannedSaWrite; key: string }) => {
      const { data, error, response } = await saWriteOf(api, w, { key });
      if (!data) throw problemOf(response, error);
      return data as ChangeRequest;
    },
    // Read again when shown next, not now: the card keeps its answer on the page, as the mockup's does.
    onSuccess: (_, { w }) => {
      void client.invalidateQueries({ queryKey: ["requests"], refetchType: "none" });
      void client.invalidateQueries({ queryKey: ["quotas"], refetchType: "none" });
      void client.invalidateQueries({ queryKey: ["namespace", w.clusterId, w.ns], refetchType: "none" });
      void client.invalidateQueries({ queryKey: ["serviceaccounts", w.clusterId, w.ns], refetchType: "none" });
    }
  });
  const send = useOneAtATime(mutation.mutateAsync);
  return { ...outcomeOf(mutation), submit: (w, key) => send({ w, key }), reset: mutation.reset };
}

/**
 * POST .../serviceaccounts/{sa}/tokens (story #24): the one direct write of cmapi. Each call issues a new token, so there is
 * no Idempotency-Key, no dry run and no replay. The answer is a credential: it is held here, in the state of the component
 * that asked, and nowhere else. It never enters Query's caches (a mutation's data stays in its MutationCache until its gcTime
 * ends), the address, storage or a log; `discard` drops it, and so does closing the panel, which unmounts its holder.
 */
export function useIssueToken(): Outcome<ServiceAccountToken> & {
  issue: (where: { clusterId: string; ns: string; sa: string }, body: TokenRequestBody) => Promise<void>;
  discard: () => void;
  /** The body of the call that was sent, and when (Date.now()): the answer is about this call, not about the form. */
  sent: { body: TokenRequestBody; at: number } | null;
} {
  const api = useApi();
  const [outcome, setOutcome] = useState<Outcome<ServiceAccountToken>>({ state: "idle" });
  const [sent, setSent] = useState<{ body: TokenRequestBody; at: number } | null>(null);
  // One call at a time: a second click while the first is in flight sends nothing, as each call is a new token.
  const inFlight = useRef(false);
  const issue = async ({ clusterId, ns, sa }: { clusterId: string; ns: string; sa: string }, body: TokenRequestBody) => {
    if (inFlight.current) return;
    inFlight.current = true;
    setOutcome({ state: "sending" });
    setSent({ body, at: Date.now() });
    try {
      const { data, error, response } = await api.POST("/api/v1/clusters/{cluster_id}/namespaces/{ns}/serviceaccounts/{sa}/tokens", {
        params: { path: { cluster_id: clusterId, ns, sa } }, body
      });
      if (!data) throw problemOf(response, error);
      setOutcome({ state: "ok", data });
    } catch (e) {
      setOutcome(outcomeOf<ServiceAccountToken>({ isPending: false, isIdle: false, error: e, data: undefined }));
    } finally {
      inFlight.current = false;
    }
  };
  return { ...outcome, issue, sent, discard: () => { setOutcome({ state: "idle" }); setSent(null); } };
}

/** GET /api/v1/tiers with no environment: the catalog of each environment that the instance serves. */
export function useCatalog(enabled = true): Result<TierCatalog> & { reload: () => void } {
  const api = useApi();
  const query = useQuery({
    queryKey: ["tiers", ""],
    enabled,
    queryFn: async ({ signal }) => {
      const { data, error, response } = await api.GET("/api/v1/tiers", { signal });
      if (!data) throw problemOf(response, error);
      return data;
    }
  });
  return { ...resultOf(query), reload: () => void query.refetch() };
}

/** GET /api/v1/admin/kpi: the answering process's cgroup figures, the database and the live KPIs (docs/17-kpis.md). */
export function useKpi(): Result<KpiView> & { reload: () => void } {
  const api = useApi();
  const query = useQuery({
    queryKey: ["kpi"],
    queryFn: async ({ signal }) => {
      const { data, error, response } = await api.GET("/api/v1/admin/kpi", { signal });
      if (!data) throw problemOf(response, error);
      return data;
    }
  });
  return { ...resultOf(query), reload: () => void query.refetch() };
}

/** GET /api/v1/policies/results: the clusters, the policies and one page of results, each page keyed on its filters and cursor. */
export function usePolicyResults(params: PolicyResultsQuery): Result<PolicyResultPage> & { reload: () => void } {
  const api = useApi();
  const query = useQuery({
    queryKey: ["policy-results", params],
    queryFn: async ({ signal }) => {
      const { data, error, response } = await api.GET("/api/v1/policies/results", { params: { query: params }, signal });
      if (!data) throw problemOf(response, error);
      return data;
    },
    // The rows of the last page stay while the next page loads.
    placeholderData: keepPreviousData
  });
  return { ...resultOf(query), reload: () => void query.refetch() };
}

/** GET /api/v1/policies/rejections: what cmapi refused before Git, one query for each page. */
export function usePolicyRejections(params: RejectionsQuery): Result<RejectionPage> & { reload: () => void } {
  const api = useApi();
  const query = useQuery({
    queryKey: ["policy-rejections", params],
    queryFn: async ({ signal }) => {
      const { data, error, response } = await api.GET("/api/v1/policies/rejections", { params: { query: params }, signal });
      if (!data) throw problemOf(response, error);
      return data;
    },
    placeholderData: keepPreviousData
  });
  return { ...resultOf(query), reload: () => void query.refetch() };
}

/** How often the Capacity tab reads GET /api/v1/capacity again while it is open (the arbitration of #302: on focus, and 60 s). */
export const CAPACITY_REFRESH_MS = 60_000;
/** How long a Placement preview answer is reused for the same ask before it is ranked again. */
export const PLACEMENT_FRESH_MS = 60_000;

/**
 * GET /api/v1/capacity: each cluster's commitment and the groups (#302). The answer carries a strong ETag and
 * `Cache-Control: private, no-cache`, so the browser's own cache sends If-None-Match on each read again and turns a 304 into
 * the stored answer: a read with nothing new costs the API a hash and moves no byte. So the query is never fresh (staleTime 0)
 * and is read again on focus and every CAPACITY_REFRESH_MS.
 */
export function useCapacity(): Result<CapacityPage> & { reload: () => void } {
  const api = useApi();
  const query = useQuery({
    queryKey: ["capacity"],
    queryFn: async ({ signal }) => {
      const { data, error, response } = await api.GET("/api/v1/capacity", { signal });
      if (!data) throw problemOf(response, error);
      return data;
    },
    refetchOnWindowFocus: true,
    staleTime: 0,
    refetchInterval: CAPACITY_REFRESH_MS
  });
  return { ...resultOf(query), reload: () => void query.refetch() };
}

/**
 * POST /api/v1/capacity:place?dryRun=true: the New namespace tab's Placement preview (#303). It ranks the clusters and holds
 * nothing. Each ask (environment, team, tier, region) is asked once a minute at most: the API's :place bucket allows 10 a
 * minute per caller (core/ratelimit.py), so moving between tiers reuses each answer instead of spending it.
 */
export function usePlacementPreview(ask: PlacementRequest | null): (Result<PlacementResult> | { state: "idle" }) & { rank: (now: PlacementRequest) => Promise<PlacementResult>; paused: boolean } {
  const api = useApi();
  const client = useQueryClient();
  const options = (a: PlacementRequest | null) => ({
    queryKey: ["placement", a],
    staleTime: PLACEMENT_FRESH_MS,
    queryFn: async ({ signal }: { signal: AbortSignal }) => {
      const { data, error, response } = await api.POST("/api/v1/capacity:place", { params: { query: { dryRun: true } }, body: a!, signal });
      if (!data) throw problemOf(response, error);
      return data;
    }
  });
  // The last ranking stays while a changed ask is ranked, so the planned cluster does not blink away.
  const query = useQuery({ ...options(ask), enabled: ask !== null, placeholderData: keepPreviousData });
  // The ranking of an ask now, from the cache when it is fresh: Check asks it, so a Check right after typing the team waits for
  // its ranking instead of finding none. A stale ranking is asked again, and offline that fetch pauses (networkMode "online":
  // query-core's fetchQuery fetches a stale query, and its retryer starts paused while canFetch is false), so its promise waits
  // for the connection. `paused` says so, for the ask shown: the page settles the ask it ranks, so the two are one query.
  const rank = (now: PlacementRequest) => client.fetchQuery(options(now));
  return { ...(ask === null ? { state: "idle" as const } : resultOf(query)), rank, paused: ask !== null && query.fetchStatus === "paused" };
}

/**
 * POST /api/v1/capacity:place: holds the first cluster that still fits for 15 minutes and returns its `placementId`, which
 * the create sends (docs/02, "Placement"). The preview is not ranked again at once: the hold is this form's own, and a ranking
 * that counted it could move the first cluster away from the plan that Submit is sending.
 */
export function usePlace(): Outcome<PlacementResult> & { place: (ask: PlacementRequest) => Promise<PlacementResult> } {
  const api = useApi();
  const mutation = useMutation({
    mutationFn: async (ask: PlacementRequest) => {
      const { data, error, response } = await api.POST("/api/v1/capacity:place", { body: ask });
      if (!data) throw problemOf(response, error);
      return data;
    }
  });
  const send = useOneAtATime(mutation.mutateAsync);
  return { ...outcomeOf(mutation), place: (ask) => send(ask) };
}

/** GET /api/v1/expirations: one query for each page, with its filters and its cursor as the key. */
export function useExpirations(params: ExpirationsQuery): Result<ExpirationPage> & { reload: () => void } {
  const api = useApi();
  const query = useQuery({
    queryKey: ["expirations", params],
    queryFn: async ({ signal }) => {
      const { data, error, response } = await api.GET("/api/v1/expirations", { params: { query: params }, signal });
      if (!data) throw problemOf(response, error);
      return data;
    },
    // The rows of the last page stay while the next page loads.
    placeholderData: keepPreviousData
  });
  return { ...resultOf(query), reload: () => void query.refetch() };
}

/** The three expiry writes of the namespaces plugin, each a POST with its own body. */
export type ExpiryChange =
  | { route: "extend"; body: { days: number } }
  | { route: "set"; body: { until: string } }
  | { route: "makePermanent"; body: Record<string, never> };

/** One expiry change as the person planned it: where, the etag it was read at, the route and the body. */
export type PlannedExpiry = { clusterId: string; ns: string; etag: string } & ExpiryChange;

/** The call of one expiry change, as a dry run or as the write: If-Match always, the Idempotency-Key on the write only. */
async function postExpiry(api: Api, change: PlannedExpiry, opts: { dryRun?: true; key?: string; signal?: AbortSignal }) {
  const path = { cluster_id: change.clusterId, ns: change.ns };
  const header = { "If-Match": ifMatchOf(change.etag), ...(opts.key ? { "Idempotency-Key": opts.key } : {}) };
  const query = opts.dryRun ? { dryRun: true } : undefined;
  const init = { params: { path, query, header }, signal: opts.signal };
  switch (change.route) {
    case "extend": return api.POST("/api/v1/clusters/{cluster_id}/namespaces/{ns}/expiration:extend", { ...init, body: change.body });
    case "set": return api.POST("/api/v1/clusters/{cluster_id}/namespaces/{ns}/expiration:set", { ...init, body: change.body });
    case "makePermanent": return api.POST("/api/v1/clusters/{cluster_id}/namespaces/{ns}/expiration:makePermanent", { ...init, body: change.body });
  }
}

/**
 * The dry run of an expiry change (`?dryRun=true`): the plan and the approval that would apply. It writes nothing and needs
 * no Idempotency-Key, so it is a read for Query, keyed on the change. `change` null asks nothing.
 */
export function useExpiryPlan(change: PlannedExpiry | null): PlanOutcome {
  const api = useApi();
  const query = useQuery({
    queryKey: ["expiry-plan", change],
    ...DRY_RUN,
    enabled: change !== null,
    queryFn: async ({ signal }) => {
      const { data, error, response } = await postExpiry(api, change!, { dryRun: true, signal });
      if (!data) throw problemOf(response, error);
      // The dry run answers 200 with a plan. A 202 here would be a written request: the API broke its contract.
      if (response.status !== 200) throw new ApiProblem({ status: 500, code: "not-a-plan", detail: `The dry run answered ${response.status}, not 200.` });
      return data as Plan;
    }
  });
  return planOutcomeOf(query, change !== null);
}

/**
 * Submits the expiry change that was planned, with the etag that it was planned at as If-Match and the caller's
 * Idempotency-Key. One write at a time. The namespace and the lists are stale after it.
 */
export function useSubmitExpiry(): Outcome<ChangeRequest> & { submit: (change: PlannedExpiry, key: string) => Promise<ChangeRequest> } {
  const api = useApi();
  const client = useQueryClient();
  const mutation = useMutation({
    mutationFn: async ({ change, key }: { change: PlannedExpiry; key: string }) => {
      const { data, error, response } = await postExpiry(api, change, { key });
      if (!data) throw problemOf(response, error);
      return data as ChangeRequest;
    },
    // Read again when shown next, not now: the form keeps its answer on the page, as the mockup's does.
    onSuccess: (_, { change }) => {
      void client.invalidateQueries({ queryKey: ["requests"], refetchType: "none" });
      void client.invalidateQueries({ queryKey: ["expirations"], refetchType: "none" });
      void client.invalidateQueries({ queryKey: ["namespace", change.clusterId, change.ns], refetchType: "none" });
      void client.invalidateQueries({ queryKey: ["expiration", change.clusterId, change.ns], refetchType: "none" });
    }
  });
  const send = useOneAtATime(mutation.mutateAsync);
  return { ...outcomeOf(mutation), submit: (planned, key) => send({ change: planned, key }) };
}

/** One action on a request (#150): its route and, for Confirm prune, the body that names the delete. */
export type RequestAction = "cancel" | "retry" | "revert" | "prune";

/**
 * POST /api/v1/requests/{request_id}:cancel, :retry or :revert, or POST /api/v1/admin/prune:confirm with the namespace and the
 * cluster of a delete. None takes a body of its own, an Idempotency-Key or a dry run (docs/04): the confirmation step is the page's.
 * After the answer the request, its events and the lists are read again at once, so every view shows the state the API moved
 * it to. One call at a time.
 */
export function useRequestAction(): Outcome<ChangeRequest> & { run: (action: RequestAction, r: Pick<ChangeRequest, "requestId" | "namespace" | "clusterId">) => Promise<ChangeRequest>; reset: () => void } {
  const api = useApi();
  const client = useQueryClient();
  const mutation = useMutation({
    mutationFn: ({ action, r }: { action: RequestAction; r: Pick<ChangeRequest, "requestId" | "namespace" | "clusterId"> }) =>
      oneInFlight(`${action} ${r.requestId}`, async () => {
        const path = { params: { path: { request_id: r.requestId } } };
        const { data, error, response } = action === "cancel" ? await api.POST("/api/v1/requests/{request_id}:cancel", path)
          : action === "retry" ? await api.POST("/api/v1/requests/{request_id}:retry", path)
          : action === "revert" ? await api.POST("/api/v1/requests/{request_id}:revert", path)
          : await api.POST("/api/v1/admin/prune:confirm", { body: { namespace: r.namespace, clusterId: r.clusterId } });
        if (!data) throw problemOf(response, error);
        return data;
      }),
    onSettled: (_, __, { r }) => {
      // A refusal says the request moved on too: read it again either way.
      void client.invalidateQueries({ queryKey: ["requests"] });
      void client.invalidateQueries({ queryKey: ["request", r.requestId] });
      void client.invalidateQueries({ queryKey: ["events", r.requestId] });
    }
  });
  const send = useOneAtATime(mutation.mutateAsync);
  return { ...outcomeOf(mutation), run: (action, r) => send({ action, r }), reset: mutation.reset };
}

/** A namespace as its delete is planned: where, and the etag it was read at (the If-Match of the delete). */
export interface PlannedDelete {
  clusterId: string;
  ns: string;
  etag: string;
}

/**
 * DELETE /api/v1/clusters/{cluster_id}/namespaces/{ns}?dryRun=true with If-Match (#150): the plan of a delete, every file it
 * removes and the approval it needs. It opens no request and needs no Idempotency-Key, so it is a read for Query.
 */
export function useDeletePlan(target: PlannedDelete | null): PlanOutcome {
  const api = useApi();
  const query = useQuery({
    queryKey: ["delete-plan", target],
    // Every dry run asks the server again (#527): Git, the protection labels and the approval rules move.
    ...DRY_RUN,
    enabled: target !== null,
    queryFn: async ({ signal }) => {
      const { clusterId, ns, etag } = target!;
      const { data, error, response } = await api.DELETE("/api/v1/clusters/{cluster_id}/namespaces/{ns}", {
        params: { path: { cluster_id: clusterId, ns }, header: { "If-Match": ifMatchOf(etag) }, query: { dryRun: true } }, signal
      });
      if (!data) throw problemOf(response, error);
      if (response.status !== 200) throw new ApiProblem({ status: 500, code: "not-a-plan", detail: `The dry run answered ${response.status}, not 200.` });
      return data as Plan;
    }
  });
  return planOutcomeOf(query, target !== null);
}

/**
 * DELETE /api/v1/clusters/{cluster_id}/namespaces/{ns}: opens the delete request, with the etag the plan was made at as If-Match
 * and the caller's Idempotency-Key. The namespace and the lists are stale after it. One call at a time.
 */
export function useDeleteNamespace(): Outcome<ChangeRequest> & { submit: (target: PlannedDelete, key: string) => Promise<ChangeRequest> } {
  const api = useApi();
  const client = useQueryClient();
  const mutation = useMutation({
    mutationFn: ({ target, key }: { target: PlannedDelete; key: string }) =>
      oneInFlight(`delete ${target.clusterId}/${target.ns}`, async () => {
        const { clusterId, ns, etag } = target;
        const { data, error, response } = await api.DELETE("/api/v1/clusters/{cluster_id}/namespaces/{ns}", {
          params: { path: { cluster_id: clusterId, ns }, header: { "If-Match": ifMatchOf(etag), "Idempotency-Key": key } }
        });
        if (!data) throw problemOf(response, error);
        return data as ChangeRequest;
      }),
    // Read again when shown next, not now: the card keeps its answer on the page, as the mockup's does.
    onSuccess: (_, { target }) => {
      void client.invalidateQueries({ queryKey: ["requests"], refetchType: "none" });
      void client.invalidateQueries({ queryKey: ["quotas"], refetchType: "none" });
      void client.invalidateQueries({ queryKey: ["namespace", target.clusterId, target.ns], refetchType: "none" });
    }
  });
  const send = useOneAtATime(mutation.mutateAsync);
  return { ...outcomeOf(mutation), submit: (target, key) => send({ target, key }) };
}

// Two helpers of this module that src/api/hooks/quotas.ts builds on as well; the others are exported where they are declared.
export { ifMatchOf, oneInFlight };
