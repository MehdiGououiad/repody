import { coreFetch, coreFetchJson } from "@/lib/api/core-fetch";
import type { components } from "@/lib/api/generated/core-schema";
import type {
  ApprovalTask,
  AuditChainVerification,
  AuditEventRecord,
  CaseListResponse,
  CaseRecord,
  FourEyesDecision,
  IdpWorkflowOption,
  PipelineRun,
  PipelineStageInput,
  PlatformSummary,
} from "./types";

export function listCases(
  params?: {
    status?: string;
    q?: string;
    limit?: number;
    offset?: number;
  },
  signal?: AbortSignal,
): Promise<CaseListResponse> {
  const search = new URLSearchParams();
  if (params?.status) search.set("status", params.status);
  if (params?.q?.trim()) search.set("q", params.q.trim());
  if (params?.limit != null) search.set("limit", String(params.limit));
  if (params?.offset != null) search.set("offset", String(params.offset));
  const qs = search.toString();
  return coreFetchJson<CaseListResponse>(`/api/core/v1/cases${qs ? `?${qs}` : ""}`, { signal });
}

export function fetchPlatformSummary(signal?: AbortSignal): Promise<PlatformSummary> {
  return coreFetchJson<PlatformSummary>("/api/core/v1/platform/summary", { signal });
}

export function fetchCaseAuditEvents(
  caseId: string,
  limit = 200,
  signal?: AbortSignal,
): Promise<AuditEventRecord[]> {
  const qs = new URLSearchParams({ case_id: caseId, limit: String(limit) });
  return coreFetchJson<AuditEventRecord[]>(`/api/core/v1/audit-events?${qs.toString()}`, {
    signal,
  });
}

export async function fetchPublishedWorkflows(signal?: AbortSignal) {
  const limit = 100;
  const workflows: components["schemas"]["WorkflowSummary"][] = [];
  for (let offset = 0; ; offset += limit) {
    const batch = await coreFetchJson<components["schemas"]["WorkflowSummary"][]>(
      `/api/core/v1/workflows?published_only=true&for_new_case=true&limit=${limit}&offset=${offset}`,
      { signal },
    );
    workflows.push(...batch);
    if (batch.length < limit) return workflows;
  }
}

export function fetchWorkflowVersion(id: string, version: number, signal?: AbortSignal) {
  return coreFetchJson<components["schemas"]["WorkflowVersionResponse"]>(
    `/api/core/v1/workflows/${encodeURIComponent(id)}/versions/${version}`,
    { signal },
  );
}

// Remove this lookup when the browser builder publishes to Core.
export async function fetchIdpWorkflows(signal?: AbortSignal): Promise<IdpWorkflowOption[]> {
  const data = await coreFetchJson<{ workflows?: IdpWorkflowOption[] }>("/api/v1/workflows", {
    signal,
  });
  return Array.isArray(data.workflows) ? data.workflows : [];
}

export async function createCase(
  payload: { external_ref?: string | null; input_payload: Record<string, unknown> },
  files: readonly File[] = [],
): Promise<CaseRecord> {
  const res = files.length
    ? await uploadCase(payload, files)
    : await coreFetch("/api/core/v1/cases", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
  return (await res.json()) as CaseRecord;
}

function uploadCase(payload: object, files: readonly File[]) {
  const form = new FormData();
  form.set("case", JSON.stringify(payload));
  for (const file of files) form.append("files", file);
  return coreFetch("/api/core/v1/cases/with-files", { method: "POST", body: form });
}

export function startPipeline(caseId: string, stages: PipelineStageInput[]): Promise<PipelineRun> {
  return coreFetchJson<PipelineRun>(`/api/core/v1/cases/${encodeURIComponent(caseId)}/pipelines`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ stages }),
  });
}

function fetchPipeline(pipelineId: string, signal?: AbortSignal): Promise<PipelineRun> {
  return coreFetchJson<PipelineRun>(`/api/core/v1/pipelines/${encodeURIComponent(pipelineId)}`, {
    signal,
  });
}

export async function fetchCasePipeline(pipelineId: string, caseId: string, signal?: AbortSignal) {
  const run = await fetchPipeline(pipelineId, signal);
  if (run.case_id !== caseId) throw new Error("The pipeline belongs to a different case.");
  const checkpoint = run.latest_approval_id
    ? await fetchApproval(run.latest_approval_id, signal)
    : null;
  if (checkpoint && checkpoint.case_id !== caseId) {
    throw new Error("The pipeline checkpoint belongs to a different case.");
  }
  return { run, checkpoint };
}

export function createApproval(
  payload: {
    case_id: string;
    stage_name: string;
    payload_snapshot: Record<string, unknown>;
  },
  headers?: HeadersInit,
): Promise<ApprovalTask> {
  return coreFetchJson<ApprovalTask>("/api/core/v1/approvals", {
    method: "POST",
    headers: { "Content-Type": "application/json", ...headers },
    body: JSON.stringify(payload),
  });
}

export function fetchApproval(approvalId: string, signal?: AbortSignal): Promise<ApprovalTask> {
  return coreFetchJson<ApprovalTask>(`/api/core/v1/approvals/${encodeURIComponent(approvalId)}`, {
    signal,
  });
}

export function submitMakerReview(
  approvalId: string,
  payload: {
    overrides: Array<{ field_path: string; after_value: unknown; reason: string }>;
    note: string;
  },
  headers?: HeadersInit,
): Promise<ApprovalTask> {
  return coreFetchJson<ApprovalTask>(
    `/api/core/v1/approvals/${encodeURIComponent(approvalId)}/make`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json", ...headers },
      body: JSON.stringify(payload),
    },
  );
}

export function submitCheckerDecision(
  approvalId: string,
  payload: { decision: FourEyesDecision; note: string; expected_updated_at: string },
  headers?: HeadersInit,
): Promise<ApprovalTask> {
  return coreFetchJson<ApprovalTask>(
    `/api/core/v1/approvals/${encodeURIComponent(approvalId)}/check`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json", ...headers },
      body: JSON.stringify(payload),
    },
  );
}

export function verifyAuditChain(signal?: AbortSignal): Promise<AuditChainVerification> {
  return coreFetchJson<AuditChainVerification>("/api/core/v1/audit-events/verify", { signal });
}
