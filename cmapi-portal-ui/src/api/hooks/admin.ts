// The hooks of the Admin tab, the KPIs tab's Reports card and the Policies tab's bundle card (stories #26 and #27): one typed
// TanStack Query hook for each endpoint, as src/api/hooks.ts has for the others. The writes here take no dry run (each route
// answers 400 dry-run-not-supported to one), so each is a confirmation and one call; the start of an operation carries the
// caller's Idempotency-Key (routers/operations.py, start_key).
import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { outcomeOf, resultOf, useApi, useOneAtATime } from "../hooks";
import type { Outcome, Result } from "../hooks";
import { ApiProblem, problemOf } from "../problem";
import type { components, operations } from "../schema.generated";

export type Version = components["schemas"]["Version"];
export type Integrations = components["schemas"]["Integrations"];
export type ReloadView = components["schemas"]["ReloadView"];
export type SwitchView = components["schemas"]["SwitchView"];
export type GitLog = components["schemas"]["GitLog"];
export type OperationPage = components["schemas"]["OperationPage"];
export type OperationSummary = components["schemas"]["OperationSummary"];
export type Operation = components["schemas"]["Operation"];
export type OperationStep = components["schemas"]["OperationStep"];
export type OperationStart = components["schemas"]["OperationStart"];
export type OperationsQuery = NonNullable<operations["operations_list_operations"]["parameters"]["query"]>;
export type KpiExport = components["schemas"]["KpiExport"];
export type NamespacesReport = components["schemas"]["NamespacesReport"];
export type QuotaEfficiencyReport = components["schemas"]["QuotaEfficiencyReport"];
export type UnmanagedReport = components["schemas"]["UnmanagedReport"];
export type PolicyBundlePage = components["schemas"]["PolicyBundlePage"];
export type PolicyBundleCluster = components["schemas"]["PolicyBundleCluster"];

/**
 * A refusal of the API with the whole problem it sent (RFC 9457): the panels show the problem as the API wrote it, extension
 * members too (`files` of 409 reload-needs-restart, `problems` of 422 config-invalid, `state` of 409 invalid-transition).
 */
export class ProblemWithBody extends ApiProblem {
  readonly body: Record<string, unknown>;

  constructor(problem: ApiProblem, body: unknown) {
    super({ status: problem.status, code: problem.code, detail: problem.detail, errors: problem.errors });
    this.body = typeof body === "object" && body !== null ? body as Record<string, unknown> : { status: problem.status, code: problem.code, detail: problem.detail };
  }
}

const refusal = (response: Response, body: unknown): ProblemWithBody => new ProblemWithBody(problemOf(response, body), body);

/** The problem of a write that was refused, with its body; null for any other outcome. */
export const problemBody = (error: unknown): Record<string, unknown> | null => (error instanceof ProblemWithBody ? error.body : null);

/** The rows of one page of each report: the mockup lists the namespaces created whole, and ten of the quota efficiency, lowest first. */
export const CREATED_LIMIT = 25;
export const EFFICIENCY_LIMIT = 10;

/** GET /api/v1/version: the running build (no permission: the route takes no token). */
export function useVersion(): Result<Version> & { reload: () => void } {
  const api = useApi();
  const query = useQuery({
    queryKey: ["version"],
    queryFn: async ({ signal }) => {
      const { data, error, response } = await api.GET("/api/v1/version", { signal });
      if (!data) throw problemOf(response, error);
      return data;
    }
  });
  return { ...resultOf(query), reload: () => void query.refetch() };
}

/** GET /api/v1/admin/integrations (clusters:read): each integration's mode, the policy engine and each cluster's import status. */
export function useIntegrations(): Result<Integrations> & { reload: () => void } {
  const api = useApi();
  const query = useQuery({
    queryKey: ["integrations"],
    queryFn: async ({ signal }) => {
      const { data, error, response } = await api.GET("/api/v1/admin/integrations", { signal });
      if (!data) throw problemOf(response, error);
      return data;
    }
  });
  return { ...resultOf(query), reload: () => void query.refetch() };
}

/** GET /api/v1/admin/auto-approval (requests:read): whether the kill switch is on, who set it, when and why. */
export function useAutoApproval(enabled: boolean): Result<SwitchView> & { reload: () => void } {
  const api = useApi();
  const query = useQuery({
    queryKey: ["auto-approval"],
    enabled,
    queryFn: async ({ signal }) => {
      const { data, error, response } = await api.GET("/api/v1/admin/auto-approval", { signal });
      if (!data) throw problemOf(response, error);
      return data;
    }
  });
  return { ...resultOf(query), reload: () => void query.refetch() };
}

/** GET /api/v1/admin/git-log (reports:read): the last commits on cluster-configs' default branch; 502 git-unavailable. */
export function useGitLog(enabled: boolean): Result<GitLog> & { reload: () => void } {
  const api = useApi();
  const query = useQuery({
    queryKey: ["git-log"],
    enabled,
    queryFn: async ({ signal }) => {
      const { data, error, response } = await api.GET("/api/v1/admin/git-log", { signal });
      if (!data) throw problemOf(response, error);
      return data;
    }
  });
  return { ...resultOf(query), reload: () => void query.refetch() };
}

/**
 * POST /api/v1/admin/reload (admin:reload). It has no dry run and no Idempotency-Key: a second reload of the same files answers
 * `unchanged`, so a call sent again is harmless. One at a time.
 */
export function useReload(): Outcome<ReloadView> & { reload: () => Promise<ReloadView>; error: unknown; reset: () => void } {
  const api = useApi();
  const client = useQueryClient();
  const mutation = useMutation({
    mutationFn: async () => {
      const { data, error, response } = await api.POST("/api/v1/admin/reload", {});
      if (!data) throw refusal(response, error);
      return data;
    },
    // The rules decide the tiers, the expiration and the approvals that the other tabs show: read them again when shown next.
    onSuccess: () => void client.invalidateQueries({ refetchType: "none" })
  });
  const send = useOneAtATime(() => mutation.mutateAsync());
  return { ...outcomeOf(mutation), reload: () => send(undefined), error: mutation.error, reset: mutation.reset };
}

/** POST /api/v1/admin/auto-approval:pause or :resume (approvals:pause), with the reason; no dry run and no key. */
export function useSwitch(): Outcome<SwitchView> & { send: (pause: boolean, reason: string) => Promise<SwitchView>; error: unknown; reset: () => void } {
  const api = useApi();
  const client = useQueryClient();
  const mutation = useMutation({
    mutationFn: async ({ pause, reason }: { pause: boolean; reason: string }) => {
      const { data, error, response } = pause
        ? await api.POST("/api/v1/admin/auto-approval:pause", { body: { reason } })
        : await api.POST("/api/v1/admin/auto-approval:resume", { body: { reason } });
      if (!data) throw refusal(response, error);
      return data;
    },
    onSuccess: (data) => client.setQueryData(["auto-approval"], data)
  });
  const send = useOneAtATime(mutation.mutateAsync);
  return { ...outcomeOf(mutation), send: (pause, reason) => send({ pause, reason }), error: mutation.error, reset: mutation.reset };
}

/** The phases in which a run has ended (core/operations.py, FINAL_RUN): its steps and its phase change no more. */
export const FINAL_PHASES: ReadonlySet<Operation["phase"]> = new Set(["Succeeded", "Failed", "Error", "Stopped"]);
/** How often a run that has not ended is read again, so the card follows its steps: the Workflow tab's interval for an open request. */
const FOLLOW_MS = 5000;

/**
 * GET /api/v1/operations (operations:run): one page, newest first, keyed on its cursor; the old page stays while the next
 * loads. A page with a run that has not ended is read again until each has.
 */
export function useOperations(params: OperationsQuery, enabled: boolean): Result<OperationPage> & { reload: () => void } {
  const api = useApi();
  const query = useQuery({
    queryKey: ["operations", params],
    enabled,
    placeholderData: keepPreviousData,
    queryFn: async ({ signal }) => {
      const { data, error, response } = await api.GET("/api/v1/operations", { params: { query: params }, signal });
      if (!data) throw problemOf(response, error);
      return data;
    },
    refetchInterval: (q) => (q.state.data?.items.some((o) => !FINAL_PHASES.has(o.phase)) ? FOLLOW_MS : false),
  });
  return { ...resultOf(query), reload: () => void query.refetch() };
}

/**
 * GET /api/v1/operations/{operation_id} (operations:run): the status of record of one run, each step row with its phase. A
 * run that has not ended is read again until it has: nothing else tells the page that a step moved.
 */
export function useOperation(operationId: string | null): Result<Operation> & { reload: () => void } {
  const api = useApi();
  const query = useQuery({
    queryKey: ["operation", operationId],
    enabled: operationId !== null,
    queryFn: async ({ signal }) => {
      const { data, error, response } = await api.GET("/api/v1/operations/{operation_id}", { params: { path: { operation_id: operationId! } }, signal });
      if (!data) throw problemOf(response, error);
      return data;
    },
    refetchInterval: (q) => (q.state.data && !FINAL_PHASES.has(q.state.data.phase) ? FOLLOW_MS : false),
  });
  return { ...resultOf(query), reload: () => void query.refetch() };
}

/**
 * POST /api/v1/operations (operations:run, and each permission its template names): starts a run with the caller's
 * Idempotency-Key. The same start sent again after a refusal or a lost answer carries the same key, so the API answers with
 * the run that the key started (start_key's description); another body with the key is 409 idempotency-replay.
 */
export function useStartOperation(): Outcome<Operation> & { start: (body: OperationStart, key: string) => Promise<Operation>; error: unknown; reset: () => void } {
  const api = useApi();
  const client = useQueryClient();
  const mutation = useMutation({
    mutationFn: async ({ body, key }: { body: OperationStart; key: string }) => {
      const { data, error, response } = await api.POST("/api/v1/operations", { params: { header: { "Idempotency-Key": key } }, body });
      if (!data) throw refusal(response, error);
      return data;
    },
    onSuccess: (data) => {
      client.setQueryData(["operation", data.operationId], data);
      void client.invalidateQueries({ queryKey: ["operations"] });
    }
  });
  const send = useOneAtATime(mutation.mutateAsync);
  return { ...outcomeOf(mutation), start: (body, key) => send({ body, key }), error: mutation.error, reset: mutation.reset };
}

/**
 * POST /api/v1/operations/{operation_id}:cancel (operations:run). No key: a second cancel answers the run as it is, and a run
 * that ended is 409 invalid-transition. One at a time.
 */
export function useCancelOperation(): Outcome<Operation> & { cancel: (operationId: string) => Promise<Operation>; error: unknown; reset: () => void } {
  const api = useApi();
  const client = useQueryClient();
  const mutation = useMutation({
    mutationFn: async (operationId: string) => {
      const { data, error, response } = await api.POST("/api/v1/operations/{operation_id}:cancel", { params: { path: { operation_id: operationId } } });
      if (!data) throw refusal(response, error);
      return data;
    },
    onSuccess: (data) => {
      client.setQueryData(["operation", data.operationId], data);
      void client.invalidateQueries({ queryKey: ["operations"] });
    },
    // A refusal by state (409) says the run moved on: read it again, so the card shows where it is now.
    onError: (_, operationId) => void client.invalidateQueries({ queryKey: ["operation", operationId] })
  });
  const send = useOneAtATime(mutation.mutateAsync);
  return { ...outcomeOf(mutation), cancel: (id) => send(id), error: mutation.error, reset: mutation.reset };
}

/**
 * GET /api/v1/reports/kpis (reports:read): one exported month, the newest without `month`. A month with no export is 404
 * object-not-found, which reads as an error with the API's detail.
 */
export function useKpiExport(month: string | null, enabled: boolean): Result<KpiExport> & { reload: () => void } {
  const api = useApi();
  const query = useQuery({
    queryKey: ["reports", "kpis", month],
    enabled,
    placeholderData: keepPreviousData,
    queryFn: async ({ signal }) => {
      const { data, error, response } = await api.GET("/api/v1/reports/kpis", { params: { query: month ? { month } : {} }, signal });
      if (!data) throw problemOf(response, error);
      return data;
    }
  });
  return { ...resultOf(query), reload: () => void query.refetch() };
}

/** GET /api/v1/reports/namespaces?createdSince=30d (reports:read): the counts of the window and one page, newest first. */
export function useNamespacesReport(cursor: string | null, enabled: boolean): Result<NamespacesReport> & { reload: () => void } {
  const api = useApi();
  const query = useQuery({
    queryKey: ["reports", "namespaces", cursor],
    enabled,
    placeholderData: keepPreviousData,
    queryFn: async ({ signal }) => {
      const { data, error, response } = await api.GET("/api/v1/reports/namespaces", { params: { query: { createdSince: "30d", limit: CREATED_LIMIT, ...(cursor ? { cursor } : {}) } }, signal });
      if (!data) throw problemOf(response, error);
      return data;
    }
  });
  return { ...resultOf(query), reload: () => void query.refetch() };
}

/** GET /api/v1/reports/quota-efficiency (reports:read): the median and one page, the least efficient first (sort=efficiency). */
export function useEfficiencyReport(cursor: string | null, enabled: boolean): Result<QuotaEfficiencyReport> & { reload: () => void } {
  const api = useApi();
  const query = useQuery({
    queryKey: ["reports", "quota-efficiency", cursor],
    enabled,
    placeholderData: keepPreviousData,
    queryFn: async ({ signal }) => {
      const { data, error, response } = await api.GET("/api/v1/reports/quota-efficiency", { params: { query: { sort: "efficiency", limit: EFFICIENCY_LIMIT, ...(cursor ? { cursor } : {}) } }, signal });
      if (!data) throw problemOf(response, error);
      return data;
    }
  });
  return { ...resultOf(query), reload: () => void query.refetch() };
}

/** GET /api/v1/reports/unmanaged-namespaces (reports:read): each cluster of the caller's environments, measured or not and why. */
export function useUnmanagedReport(enabled: boolean): Result<UnmanagedReport> & { reload: () => void } {
  const api = useApi();
  const query = useQuery({
    queryKey: ["reports", "unmanaged"],
    enabled,
    queryFn: async ({ signal }) => {
      const { data, error, response } = await api.GET("/api/v1/reports/unmanaged-namespaces", { signal });
      if (!data) throw problemOf(response, error);
      return data;
    }
  });
  return { ...resultOf(query), reload: () => void query.refetch() };
}

/** GET /api/v1/policies (objects:read): each cluster's bundle against this instance's render, by each policy's digest. */
export function usePolicyBundle(enabled: boolean): Result<PolicyBundlePage> & { reload: () => void } {
  const api = useApi();
  const query = useQuery({
    queryKey: ["policy-bundle"],
    enabled,
    queryFn: async ({ signal }) => {
      const { data, error, response } = await api.GET("/api/v1/policies", { signal });
      if (!data) throw problemOf(response, error);
      return data;
    }
  });
  return { ...resultOf(query), reload: () => void query.refetch() };
}
