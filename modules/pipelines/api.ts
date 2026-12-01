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

async function readError(response: Response): Promise<string> {
  try {
    const body = (await response.json()) as { detail?: unknown };
    if (typeof body.detail === "string" && body.detail.trim()) return body.detail;
  } catch {
    // Ignore non-JSON error payloads.
  }
  return `HTTP ${response.status}`;
}

export async function listCases(params?: {
  status?: string;
  q?: string;
  limit?: number;
  offset?: number;
}): Promise<CaseListResponse> {
  const search = new URLSearchParams();
  if (params?.status) search.set("status", params.status);
  if (params?.q?.trim()) search.set("q", params.q.trim());
  if (params?.limit != null) search.set("limit", String(params.limit));
  if (params?.offset != null) search.set("offset", String(params.offset));
  const qs = search.toString();
  const res = await fetch(`/api/core/v1/cases${qs ? `?${qs}` : ""}`, { cache: "no-store" });
  if (!res.ok) throw new Error(await readError(res));
  return (await res.json()) as CaseListResponse;
}

export async function fetchPlatformSummary(): Promise<PlatformSummary> {
  const res = await fetch("/api/core/v1/platform/summary", { cache: "no-store" });
  if (!res.ok) throw new Error(await readError(res));
  return (await res.json()) as PlatformSummary;
}

export async function fetchCaseAuditEvents(
  caseId: string,
  limit = 200,
): Promise<AuditEventRecord[]> {
  const qs = new URLSearchParams({ case_id: caseId, limit: String(limit) });
  const res = await fetch(`/api/core/v1/audit-events?${qs.toString()}`, { cache: "no-store" });
  if (!res.ok) throw new Error(await readError(res));
  return (await res.json()) as AuditEventRecord[];
}

export async function fetchIdpWorkflows(): Promise<IdpWorkflowOption[]> {
  const res = await fetch("/api/v1/workflows", { cache: "no-store" });
  if (!res.ok) throw new Error(await readError(res));
  const data = (await res.json()) as { workflows?: IdpWorkflowOption[] };
  return Array.isArray(data.workflows) ? data.workflows : [];
}

export async function createCase(
  payload: { external_ref?: string | null; input_payload: Record<string, unknown> },
  files: readonly File[] = [],
): Promise<CaseRecord> {
  const res = files.length
    ? await uploadCase(payload, files)
    : await fetch("/api/core/v1/cases", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
  if (!res.ok) throw new Error(await readError(res));
  return (await res.json()) as CaseRecord;
}

function uploadCase(payload: object, files: readonly File[]) {
  const form = new FormData();
  form.set("case", JSON.stringify(payload));
  for (const file of files) form.append("files", file);
  return fetch("/api/core/v1/cases/with-files", { method: "POST", body: form });
}

export async function startPipeline(
  caseId: string,
  stages: PipelineStageInput[],
): Promise<PipelineRun> {
  const res = await fetch(`/api/core/v1/cases/${encodeURIComponent(caseId)}/pipelines`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ stages }),
  });
  if (!res.ok) throw new Error(await readError(res));
  return (await res.json()) as PipelineRun;
}

async function fetchPipeline(pipelineId: string): Promise<PipelineRun> {
  const res = await fetch(`/api/core/v1/pipelines/${encodeURIComponent(pipelineId)}`, {
    cache: "no-store",
  });
  if (!res.ok) throw new Error(await readError(res));
  return (await res.json()) as PipelineRun;
}

export async function fetchCasePipeline(pipelineId: string, caseId: string) {
  const run = await fetchPipeline(pipelineId);
  if (run.case_id !== caseId) throw new Error("The pipeline belongs to a different case.");
  if (run.status !== "waiting_approval" && !run.finished_at) {
    return { run, checkpoint: null };
  }

  const matches = await listCases({ q: caseId, limit: 10 });
  const approvalId = matches.items.find((item) => item.id === caseId)?.approval_id;
  return { run, checkpoint: approvalId ? await fetchApproval(approvalId) : null };
}

export async function createApproval(
  payload: {
    case_id: string;
    stage_name: string;
    payload_snapshot: Record<string, unknown>;
  },
  headers?: HeadersInit,
): Promise<ApprovalTask> {
  const res = await fetch("/api/core/v1/approvals", {
    method: "POST",
    headers: { "Content-Type": "application/json", ...headers },
    body: JSON.stringify(payload),
  });
  if (!res.ok) throw new Error(await readError(res));
  return (await res.json()) as ApprovalTask;
}

export async function fetchApproval(approvalId: string): Promise<ApprovalTask> {
  const res = await fetch(`/api/core/v1/approvals/${encodeURIComponent(approvalId)}`, {
    cache: "no-store",
  });
  if (!res.ok) throw new Error(await readError(res));
  return (await res.json()) as ApprovalTask;
}

export async function submitMakerReview(
  approvalId: string,
  payload: {
    overrides: Array<{ field_path: string; after_value: unknown; reason: string }>;
    note: string;
  },
  headers?: HeadersInit,
): Promise<ApprovalTask> {
  const res = await fetch(`/api/core/v1/approvals/${encodeURIComponent(approvalId)}/make`, {
    method: "POST",
    headers: { "Content-Type": "application/json", ...headers },
    body: JSON.stringify(payload),
  });
  if (!res.ok) throw new Error(await readError(res));
  return (await res.json()) as ApprovalTask;
}

export async function submitCheckerDecision(
  approvalId: string,
  payload: { decision: FourEyesDecision; note: string; expected_updated_at: string },
  headers?: HeadersInit,
): Promise<ApprovalTask> {
  const res = await fetch(`/api/core/v1/approvals/${encodeURIComponent(approvalId)}/check`, {
    method: "POST",
    headers: { "Content-Type": "application/json", ...headers },
    body: JSON.stringify(payload),
  });
  if (!res.ok) throw new Error(await readError(res));
  return (await res.json()) as ApprovalTask;
}

export async function verifyAuditChain(): Promise<AuditChainVerification> {
  const res = await fetch("/api/core/v1/audit-events/verify", { cache: "no-store" });
  if (!res.ok) throw new Error(await readError(res));
  return (await res.json()) as AuditChainVerification;
}
