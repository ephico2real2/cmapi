// The hooks of the Quotas tab's proposed regions and the Capacity tab's (#22, #26, #27, #29 and #15's namespace reads), built
// from the approved round of PR #936: one typed TanStack Query hook for each endpoint, as src/api/hooks.ts has for the rest.
// Each read is keyed on what it reads; each write sends what its route takes: a dry run first where the route has one, an
// Idempotency-Key where the route reads one, and If-Match where the route checks the namespace's etag.
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import type { QueryClient } from "@tanstack/react-query";
import { ApiProblem, problemOf } from "../problem";
import type { components } from "../schema.generated";
import { ifMatchOf, oneInFlight, outcomeOf, resultOf, useApi, useOneAtATime } from "../hooks";
import type { ChangeRequest, Outcome, Plan, Result } from "../hooks";
import type { Api } from "../client";

export type NamespaceDrift = components["schemas"]["NamespaceDrift"];
export type RoleList = components["schemas"]["RoleList"];
export type RoleView = components["schemas"]["RoleView"];
export type BindingList = components["schemas"]["BindingList"];
export type BindingView = components["schemas"]["BindingView"];
export type NamespaceUsage = components["schemas"]["NamespaceUsageWindow"];
export type NamespaceAnalysis = components["schemas"]["NamespaceAnalysis"];
export type Recommendation = components["schemas"]["Recommendation"];
export type RecommendationList = components["schemas"]["RecommendationList"];
export type LimitRangeView = components["schemas"]["LimitRangeView"];
export type MetadataView = components["schemas"]["MetadataView"];
export type TierView = components["schemas"]["TierView"];
export type TierNamespacePage = components["schemas"]["TierNamespacePage"];
export type Operation = components["schemas"]["Operation"];
export type FleetHistory = components["schemas"]["FleetCapacityHistory"];
export type Forecast = components["schemas"]["CapacityForecast"];
export type CapacityReports = components["schemas"]["CapacityReports"];
export type CapacityCheck = components["schemas"]["CapacityCheck"];
export type AnalysisPage = components["schemas"]["AnalysisPage"];
export type SweepRun = components["schemas"]["SweepRun"];
export type Kind = "risk" | "waste" | "info" | "ok";

type Reload<T> = Result<T> & { reload: () => void };

/** One GET of the API as a Query: a 403 is the forbidden state, a 5xx or no answer the error state, never an empty answer. */
function useRead<T>(key: readonly unknown[], enabled: boolean, get: (api: Api, signal: AbortSignal) => Promise<{ data?: T; error?: unknown; response: Response }>): Reload<T> {
  const api = useApi();
  const query = useQuery({
    queryKey: key,
    enabled,
    queryFn: async ({ signal }) => {
      const { data, error, response } = await get(api, signal);
      if (data === undefined) throw problemOf(response, error);
      return data;
    }
  });
  return { ...resultOf(query), reload: () => void query.refetch() };
}

const pathOf = (clusterId: string, ns: string) => ({ cluster_id: clusterId, ns });
const known = (...parts: string[]) => parts.every((p) => p !== "");

/**
 * GET .../namespaces/{ns}/drift (#15): the namespace's folder on Git's default branch against the cluster, read live from
 * the API server, never from the watch cache. It is a read of the whole folder on each call, so it is not read again on its own:
 * the card's Reload reads it again.
 */
export const useDrift = (clusterId: string, ns: string, enabled: boolean): Reload<NamespaceDrift> =>
  useRead(["drift", clusterId, ns], enabled && known(clusterId, ns), (api, signal) =>
    api.GET("/api/v1/clusters/{cluster_id}/namespaces/{ns}/drift", { params: { path: pathOf(clusterId, ns) }, signal }));

/** GET .../namespaces/{ns}/roles (#15): the namespace's Roles with their rules, read live through the cluster's reader. */
export const useNsRoles = (clusterId: string, ns: string, enabled: boolean): Reload<RoleList> =>
  useRead(["ns-roles", clusterId, ns], enabled && known(clusterId, ns), (api, signal) =>
    api.GET("/api/v1/clusters/{cluster_id}/namespaces/{ns}/roles", { params: { path: pathOf(clusterId, ns), query: { limit: 100 } }, signal }));

/** GET .../namespaces/{ns}/rolebindings (#15): each RoleBinding with its role, its subjects and who made it. */
export const useNsRoleBindings = (clusterId: string, ns: string, enabled: boolean): Reload<BindingList> =>
  useRead(["ns-rolebindings", clusterId, ns], enabled && known(clusterId, ns), (api, signal) =>
    api.GET("/api/v1/clusters/{cluster_id}/namespaces/{ns}/rolebindings", { params: { path: pathOf(clusterId, ns), query: { limit: 100 } }, signal }));

/** GET .../namespaces/{ns}/usage?window=14d (#27): the 14-day figures from Thanos, with the watch's requests and quota beside them. */
export const useNsUsage = (clusterId: string, ns: string, enabled: boolean): Reload<NamespaceUsage> =>
  useRead(["ns-usage", clusterId, ns], enabled && known(clusterId, ns), (api, signal) =>
    api.GET("/api/v1/clusters/{cluster_id}/namespaces/{ns}/usage", { params: { path: pathOf(clusterId, ns), query: { window: "14d" } }, signal }));

/** GET .../namespaces/{ns}/analysis (#27, #29): the latest sweep's verdicts and the namespace's recommendation. */
export const useNsAnalysis = (clusterId: string, ns: string, enabled: boolean): Reload<NamespaceAnalysis> =>
  useRead(["ns-analysis", clusterId, ns], enabled && known(clusterId, ns), (api, signal) =>
    api.GET("/api/v1/clusters/{cluster_id}/namespaces/{ns}/analysis", { params: { path: pathOf(clusterId, ns) }, signal }));

/** GET .../namespaces/{ns}/limitrange (#22): the tier's limits, Git's and the cluster's, and the etag that PUT and PATCH send. */
export const useLimitRange = (clusterId: string, ns: string, enabled: boolean): Reload<LimitRangeView> =>
  useRead(["limitrange", clusterId, ns], enabled && known(clusterId, ns), (api, signal) =>
    api.GET("/api/v1/clusters/{cluster_id}/namespaces/{ns}/limitrange", { params: { path: pathOf(clusterId, ns) }, signal }));

/** GET .../namespaces/{ns}/metadata (#481): each label and annotation with its value in Git, on the cluster and its owner. */
export const useNsMetadata = (clusterId: string, ns: string, enabled: boolean): Reload<MetadataView> =>
  useRead(["ns-metadata", clusterId, ns], enabled && known(clusterId, ns), (api, signal) =>
    api.GET("/api/v1/clusters/{cluster_id}/namespaces/{ns}/metadata", { params: { path: pathOf(clusterId, ns) }, signal }));

/** GET /api/v1/tiers/{tier} (#26): the tier resolved in each environment of the instance that offers it. */
export const useTier = (tier: string, enabled: boolean): Reload<TierView> =>
  useRead(["tier", tier], enabled && known(tier), (api, signal) => api.GET("/api/v1/tiers/{tier}", { params: { path: { tier } }, signal }));

/** The page size of the tier catalog's namespaces: the mockup shows the first 10 (tiersView(): `limit=10`). */
export const TIER_PAGE = 10;

/** GET /api/v1/tiers/{tier}/namespaces (#26): one page of the tier's namespaces, `current` or `outdated` or both, with the facets. */
export const useTierNamespaces = (tier: string, state: "" | "current" | "outdated", enabled: boolean): Reload<TierNamespacePage> =>
  useRead(["tier-namespaces", tier, state], enabled && known(tier), (api, signal) =>
    api.GET("/api/v1/tiers/{tier}/namespaces", { params: { path: { tier }, query: { limit: TIER_PAGE, ...(state ? { state } : {}) } }, signal }));

/** GET /api/v1/capacity/history?groupBy=environment&resolution=1d (#27): each environment's commitment by day. */
export const useFleetHistory = (enabled: boolean): Reload<FleetHistory> =>
  useRead(["capacity-history", "environment", "1d"], enabled, (api, signal) =>
    api.GET("/api/v1/capacity/history", { params: { query: { groupBy: "environment", resolution: "1d" } }, signal }));

/** GET /api/v1/capacity/forecast?groupBy=environment (#27): the 90-day trend and the days to each target. */
export const useForecast = (enabled: boolean): Reload<Forecast> =>
  useRead(["capacity-forecast", "environment"], enabled, (api, signal) =>
    api.GET("/api/v1/capacity/forecast", { params: { query: { groupBy: "environment" } }, signal }));

/** GET /api/v1/capacity/reports?kind= (#29): the stored placement backtests or rebalance reports (reports:read). */
export const useCapacityReports = (kind: "placement-backtest" | "rebalance", enabled: boolean): Reload<CapacityReports> =>
  useRead(["capacity-reports", kind], enabled, (api, signal) =>
    api.GET("/api/v1/capacity/reports", { params: { query: { kind } }, signal }));

/** The page size of the usage analysis by cluster: the mockup shows the first 10 (capExtras(): `limit=10`). */
export const ANALYSIS_PAGE = 10;

/**
 * GET /api/v1/clusters/{id}/analysis/namespaces?kind= (#27): one cluster's namespaces of one verdict kind, with the count of
 * each kind over the other filters (#971, #994), which the verdict chips show.
 */
export const useAnalysisList = (clusterId: string, kind: Kind, enabled: boolean): Reload<AnalysisPage> =>
  useRead(["analysis-list", clusterId, kind], enabled && known(clusterId), (api, signal) =>
    api.GET("/api/v1/clusters/{cluster_id}/analysis/namespaces", { params: { path: { cluster_id: clusterId }, query: { kind, limit: ANALYSIS_PAGE } }, signal }));

/** GET /api/v1/clusters/{id}/analysis/recommendations?state=open (#29): the cluster's open recommendations. */
export const useOpenRecommendations = (clusterId: string, enabled: boolean): Reload<RecommendationList> =>
  useRead(["recommendations", clusterId, "open"], enabled && known(clusterId), (api, signal) =>
    api.GET("/api/v1/clusters/{cluster_id}/analysis/recommendations", { params: { path: { cluster_id: clusterId }, query: { state: "open" } }, signal }));

/**
 * A write of the namespace detail that has a dry run and needs the namespace's etag: a recommendation's :apply (#29), or a
 * change of the container limits, some values (PATCH, a JSON Merge Patch) or the whole set (PUT) (#22).
 */
export type PlannedNsWrite =
  | { route: "apply"; clusterId: string; ns: string; rid: string; etag: string; body: components["schemas"]["ApplyBody"] }
  | { route: "limits"; method: "PATCH"; clusterId: string; ns: string; etag: string; body: components["schemas"]["LimitRangePatch"] }
  | { route: "limits"; method: "PUT"; clusterId: string; ns: string; etag: string; body: components["schemas"]["LimitRangePut"] };

/** The call of one write, as its dry run or as the write: If-Match always, the Idempotency-Key on the write only. */
function nsWriteOf(api: Api, w: PlannedNsWrite, opts: { dryRun?: true; key?: string; signal?: AbortSignal }) {
  const header = { "If-Match": ifMatchOf(w.etag), ...(opts.key ? { "Idempotency-Key": opts.key } : {}) };
  const query = opts.dryRun ? { dryRun: true } : undefined;
  if (w.route === "apply") {
    return api.POST("/api/v1/clusters/{cluster_id}/namespaces/{ns}/recommendations/{rid}:apply", {
      params: { path: { cluster_id: w.clusterId, ns: w.ns, rid: w.rid }, query, header }, body: w.body, signal: opts.signal });
  }
  const init = { params: { path: pathOf(w.clusterId, w.ns), query, header }, signal: opts.signal };
  return w.method === "PUT"
    ? api.PUT("/api/v1/clusters/{cluster_id}/namespaces/{ns}/limitrange", { ...init, body: w.body })
    : api.PATCH("/api/v1/clusters/{cluster_id}/namespaces/{ns}/limitrange", { ...init, body: w.body });
}

/**
 * The dry run of a write (`?dryRun=true`): the plan, its approval, its capacity check and the files. It writes nothing and takes
 * no Idempotency-Key, so it is a read for Query, keyed on the write; each Check asks the server again (#527). `offline`: the
 * browser is offline, so the check is held, not sent, and is sent when the browser is online again (#1013).
 */
export function useNsWritePlan(w: PlannedNsWrite | null): Outcome<Plan> & { offline: boolean; reload: () => void } {
  const api = useApi();
  const query = useQuery({
    queryKey: ["ns-write-plan", w],
    staleTime: 0,
    gcTime: 0,
    enabled: w !== null,
    queryFn: async ({ signal }) => {
      const { data, error, response } = await nsWriteOf(api, w!, { dryRun: true, signal });
      if (!data) throw problemOf(response, error);
      // The dry run answers 200 with a plan. A 202 here would be a written request: the API broke its contract.
      if (response.status !== 200) throw new ApiProblem({ status: 500, code: "not-a-plan", detail: `The dry run answered ${response.status}, not 200.` });
      return data as Plan;
    }
  });
  if (w === null) return { state: "idle", offline: false, reload: () => undefined };
  const reload = () => void query.refetch();
  // Query keeps the last answer in `data` while it asks again, so `data` is this check's only once the fetch is idle. A check
  // in flight is "fetching"; offline it is "paused": not sent until the browser is online again (TanStack Query, Network
  // Mode: "paused: The query is not executing - it is paused until you have connection again").
  if (query.fetchStatus === "paused") return { state: "idle", offline: true, reload };
  if (query.fetchStatus === "fetching") return { state: "sending", offline: false, reload };
  return { ...outcomeOf({ isPending: false, isIdle: false, error: query.error, data: query.data }), offline: false, reload };
}

/** What a namespace's change makes stale: read again when shown next, not now, so a card keeps its answer on the page. */
function staleAfterChange(client: QueryClient, clusterId: string, ns: string, extra: readonly (readonly unknown[])[] = []) {
  for (const key of [["requests"], ["quotas"], ["namespace", clusterId, ns], ["quota", clusterId, ns], ["drift", clusterId, ns], ...extra]) {
    void client.invalidateQueries({ queryKey: key, refetchType: "none" });
  }
}

/** Submits a write that was checked, with the caller's Idempotency-Key and the etag its plan was made at. One at a time. */
export function useSubmitNsWrite(): Outcome<ChangeRequest> & { submit: (w: PlannedNsWrite, key: string) => Promise<ChangeRequest>; reset: () => void } {
  const api = useApi();
  const client = useQueryClient();
  const mutation = useMutation({
    mutationFn: async ({ w, key }: { w: PlannedNsWrite; key: string }) => {
      const { data, error, response } = await nsWriteOf(api, w, { key });
      if (!data) throw problemOf(response, error);
      return data as ChangeRequest;
    },
    onSuccess: (_, { w }) => {
      staleAfterChange(client, w.clusterId, w.ns, w.route === "apply" ? [["analysis-list", w.clusterId], ["recommendations", w.clusterId]] : [["limitrange", w.clusterId, w.ns]]);
      // An applied recommendation is read again now: its card says "Not open any more", as the mockup's does, beside the 202.
      if (w.route === "apply") void client.invalidateQueries({ queryKey: ["ns-analysis", w.clusterId, w.ns] });
    }
  });
  const send = useOneAtATime(mutation.mutateAsync);
  return { ...outcomeOf(mutation), submit: (w, key) => send({ w, key }), reset: mutation.reset };
}

export interface Dismissal { clusterId: string; ns: string; rid: string; reason: string; until: string }

/**
 * POST .../recommendations/{rid}:dismiss (#29): a reason and an end date. It changes no cluster and opens no request, so the
 * route has no dry run and reads no Idempotency-Key; a second dismissal of the same recommendation is 409 recommendation-not-open.
 */
export function useDismiss(): Outcome<Recommendation> & { dismiss: (d: Dismissal) => Promise<Recommendation>; reset: () => void } {
  const api = useApi();
  const client = useQueryClient();
  const mutation = useMutation({
    mutationFn: async (d: Dismissal) => {
      const { data, error, response } = await api.POST("/api/v1/clusters/{cluster_id}/namespaces/{ns}/recommendations/{rid}:dismiss", {
        params: { path: { cluster_id: d.clusterId, ns: d.ns, rid: d.rid } }, body: { reason: d.reason, until: d.until } });
      if (!data) throw problemOf(response, error);
      return data;
    },
    onSuccess: (_, d) => {
      for (const key of [["analysis-list", d.clusterId], ["recommendations", d.clusterId]]) void client.invalidateQueries({ queryKey: key, refetchType: "none" });
      // The dismissed recommendation is read again now: its card says until when, as the mockup's does, beside the 200.
      void client.invalidateQueries({ queryKey: ["ns-analysis", d.clusterId, d.ns] });
    }
  });
  const send = useOneAtATime(mutation.mutateAsync);
  return { ...outcomeOf(mutation), dismiss: send, reset: mutation.reset };
}

export interface RerenderStart { tier: string; environments: string[] }

/**
 * The Idempotency-Key of each start that has no final answer yet, by its body (#992). It outlives the confirmation that sent
 * it: a start whose answer was lost (no answer, a cut answer, a 5xx) may have started the run, so the same start sent again,
 * from the same confirmation or from one opened again, carries the same key, and the API answers it with that run
 * (routers/operations.py, start: "Of two starts with one key ... the second ... finds the first one's run"). A final answer, a
 * 202 or a refusal, ends it; the next start of the same body is a new run with a new key.
 */
const pendingStarts = new Map<string, string>();
const startKeyOf = (fingerprint: string): string => {
  const held = pendingStarts.get(fingerprint);
  if (held) return held;
  const key = crypto.randomUUID();
  pendingStarts.set(fingerprint, key);
  return key;
};

/**
 * POST /api/v1/operations with the tiers-rerender template (#26): the run opens one ordinary request for each outdated namespace.
 * It takes an Idempotency-Key (routers/operations.py, start_key), kept until the start has a final answer (#992), and has no
 * dry run: a start is not a plan of a request. One call in flight for each start, across the confirmations that send it.
 */
export function useStartRerender(): Outcome<Operation> & { start: (s: RerenderStart) => Promise<Operation>; reset: () => void } {
  const api = useApi();
  const client = useQueryClient();
  const mutation = useMutation({
    mutationFn: async (s: RerenderStart) => {
      const body = { template: "tiers-rerender", parameters: { tier: s.tier, environments: s.environments } };
      const fingerprint = JSON.stringify(body);
      const key = startKeyOf(fingerprint);
      return oneInFlight(`operations ${key}`, async () => {
        let answered: Response | undefined;
        try {
          const { data, error, response } = await api.POST("/api/v1/operations", { params: { header: { "Idempotency-Key": key } }, body });
          answered = response;
          if (!data) throw problemOf(response, error);
          return data;
        } finally {
          // A 2xx or a 4xx is the API's final answer; no answer or a 5xx leaves the key for the same start sent again.
          if (answered && answered.status < 500) pendingStarts.delete(fingerprint);
        }
      });
    },
    onSuccess: (_, s) => void client.invalidateQueries({ queryKey: ["tier-namespaces", s.tier], refetchType: "none" })
  });
  const send = useOneAtATime(mutation.mutateAsync);
  return { ...outcomeOf(mutation), start: send, reset: mutation.reset };
}

/** POST /api/v1/clusters/{id}/analysis/sweeps:run (#27): queues the cluster's usage sweep now. No dry run, no Idempotency-Key. */
export function useRunSweep(): Outcome<SweepRun> & { run: (clusterId: string) => Promise<SweepRun>; reset: () => void } {
  const api = useApi();
  const mutation = useMutation({
    mutationFn: async (clusterId: string) => {
      const { data, error, response } = await api.POST("/api/v1/clusters/{cluster_id}/analysis/sweeps:run", { params: { path: { cluster_id: clusterId } } });
      if (!data) throw problemOf(response, error);
      return data;
    }
  });
  const send = useOneAtATime(mutation.mutateAsync);
  return { ...outcomeOf(mutation), run: send, reset: mutation.reset };
}

/**
 * POST /api/v1/capacity:check (#27): whether a size fits a cluster now. A read that the API answers with POST: it holds
 * nothing and changes nothing, so it needs no confirmation and no key. Each Check asks again; the answer is not cached.
 */
export function useCapacityCheck(): Outcome<CapacityCheck> & { check: (clusterId: string, tier: string) => Promise<CapacityCheck>; asked: { clusterId: string; tier: string } | null } {
  const api = useApi();
  const mutation = useMutation({
    mutationFn: async ({ clusterId, tier }: { clusterId: string; tier: string }) => {
      const { data, error, response } = await api.POST("/api/v1/capacity:check", { body: { clusterId, tier } });
      if (!data) throw problemOf(response, error);
      return data;
    }
  });
  const send = useOneAtATime(mutation.mutateAsync);
  return { ...outcomeOf(mutation), check: (clusterId, tier) => send({ clusterId, tier }), asked: mutation.variables ?? null };
}
