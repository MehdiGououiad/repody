import { coreClient, coreFetch, unwrapCore } from "@/lib/api/core-client";
import type { CoreSchema } from "@/lib/types";
import type {
  ApprovalTask,
  AuditChainVerification,
  AuditEventRecord,
  CaseListResponse,
  CaseRecord,
  CaseStatus,
  FourEyesDecision,
  PipelineRun,
  PipelineStageInput,
  PlatformSummary,
} from "./types";

export async function listCases(
  params?: {
    status?: CaseStatus;
    q?: string;
    limit?: number;
    offset?: number;
  },
  signal?: AbortSignal,
): Promise<CaseListResponse> {
  return unwrapCore(
    await coreClient.GET("/v1/cases", {
      params: {
        query: {
          status: params?.status,
          q: params?.q?.trim() || undefined,
          limit: params?.limit,
          offset: params?.offset,
        },
      },
      signal,
    }),
  );
}

export async function fetchPlatformSummary(signal?: AbortSignal): Promise<PlatformSummary> {
  return unwrapCore(await coreClient.GET("/v1/platform/summary", { signal }));
}

export async function fetchCaseAuditEvents(
  caseId: string,
  limit = 200,
  signal?: AbortSignal,
): Promise<AuditEventRecord[]> {
  return unwrapCore(
    await coreClient.GET("/v1/audit-events", {
      params: { query: { case_id: caseId, limit } },
      signal,
    }),
  );
}

export async function fetchPublishedWorkflows(
  signal?: AbortSignal,
): Promise<CoreSchema["WorkflowSummary"][]> {
  const limit = 100;
  const workflows: CoreSchema["WorkflowSummary"][] = [];
  for (let offset = 0; ; offset += limit) {
    const batch = unwrapCore(
      await coreClient.GET("/v1/workflows", {
        params: { query: { published_only: true, for_new_case: true, limit, offset } },
        signal,
      }),
    );
    workflows.push(...batch);
    if (batch.length < limit) return workflows;
  }
}

export async function fetchWorkflowVersion(
  id: string,
  version: number,
  signal?: AbortSignal,
): Promise<CoreSchema["WorkflowVersionResponse"]> {
  return unwrapCore(
    await coreClient.GET("/v1/workflows/{workflow_id}/versions/{version}", {
      params: { path: { workflow_id: id, version } },
      signal,
    }),
  );
}

export async function createCase(
  payload: { external_ref?: string | null; input_payload: Record<string, unknown> },
  files: readonly File[] = [],
): Promise<CaseRecord> {
  if (files.length) {
    const form = new FormData();
    form.set("case", JSON.stringify(payload));
    for (const file of files) form.append("files", file);
    const res = await coreFetch("/api/core/v1/cases/with-files", { method: "POST", body: form });
    return (await res.json()) as CaseRecord;
  }
  return unwrapCore(
    await coreClient.POST("/v1/cases", {
      body: {
        external_ref: payload.external_ref ?? null,
        input_payload: payload.input_payload,
      },
    }),
  );
}

export async function startPipeline(
  caseId: string,
  stages: PipelineStageInput[],
): Promise<PipelineRun> {
  return unwrapCore(
    await coreClient.POST("/v1/cases/{case_id}/pipelines", {
      params: { path: { case_id: caseId } },
      body: { stages },
    }),
  );
}

async function fetchPipeline(pipelineId: string, signal?: AbortSignal): Promise<PipelineRun> {
  return unwrapCore(
    await coreClient.GET("/v1/pipelines/{pipeline_id}", {
      params: { path: { pipeline_id: pipelineId } },
      signal,
    }),
  );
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

export async function createApproval(
  payload: {
    case_id: string;
    stage_name: string;
    payload_snapshot: Record<string, unknown>;
  },
  headers?: HeadersInit,
): Promise<ApprovalTask> {
  return unwrapCore(
    await coreClient.POST("/v1/approvals", {
      body: payload,
      headers,
    }),
  );
}

export async function fetchApproval(
  approvalId: string,
  signal?: AbortSignal,
): Promise<ApprovalTask> {
  return unwrapCore(
    await coreClient.GET("/v1/approvals/{approval_id}", {
      params: { path: { approval_id: approvalId } },
      signal,
    }),
  );
}

export async function submitMakerReview(
  approvalId: string,
  payload: {
    overrides: Array<{ field_path: string; after_value: unknown; reason: string }>;
    note: string;
  },
  headers?: HeadersInit,
): Promise<ApprovalTask> {
  return unwrapCore(
    await coreClient.POST("/v1/approvals/{approval_id}/make", {
      params: { path: { approval_id: approvalId } },
      body: payload,
      headers,
    }),
  );
}

export async function submitCheckerDecision(
  approvalId: string,
  payload: { decision: FourEyesDecision; note: string; expected_updated_at: string },
  headers?: HeadersInit,
): Promise<ApprovalTask> {
  return unwrapCore(
    await coreClient.POST("/v1/approvals/{approval_id}/check", {
      params: { path: { approval_id: approvalId } },
      body: payload,
      headers,
    }),
  );
}

export async function verifyAuditChain(signal?: AbortSignal): Promise<AuditChainVerification> {
  return unwrapCore(await coreClient.GET("/v1/audit-events/verify", { signal }));
}
