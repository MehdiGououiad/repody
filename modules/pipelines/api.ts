import type { QueryState } from "@tanstack/react-query";
import { ApiError, isTransientApiError } from "@/lib/api/api-error";
import { getApproval } from "@/lib/api/generated/core/approvals/approvals";
import {
  createCase,
  downloadCaseArtifact,
  getCase,
  uploadCase,
} from "@/lib/api/generated/core/cases/cases";
import { mergeIdpReportPayloads, type MergedIdpReports } from "./helpers";
import { getPipeline } from "@/lib/api/generated/core/pipelines/pipelines";
import { listWorkflows } from "@/lib/api/generated/core/workflows/workflows";
import type {
  CreateCaseRequest,
  PipelineRunResponse,
  WorkflowSummary,
} from "@/lib/api/generated/core/model";

const WORKFLOW_PAGE = 100;
const PIPELINE_POLL_MS = 5_000;

/** Every published workflow a new case can use, page after page. */
export async function fetchPublishedWorkflows(signal?: AbortSignal) {
  const workflows: WorkflowSummary[] = [];
  for (let offset = 0; ; offset += WORKFLOW_PAGE) {
    const batch = await listWorkflows(
      { published_only: true, for_new_case: true, limit: WORKFLOW_PAGE, offset },
      { signal },
    );
    workflows.push(...batch);
    if (batch.length < WORKFLOW_PAGE) break;
  }
  return workflows.flatMap(({ id, name, published_version: version }) =>
    version === null ? [] : [{ id, name, version, key: `${id}:${version}` }],
  );
}

/** A case with its source documents (multipart), or without (JSON). */
export function createCaseWithFiles(
  payload: CreateCaseRequest,
  files: readonly File[],
  key: string,
) {
  const options = { headers: { "Idempotency-Key": key } };
  return files.length
    ? uploadCase({ case: JSON.stringify(payload), files: [...files] }, options)
    : createCase(payload, options);
}

/** Poll every 5 s while active or transiently unreachable; stop on finish or permanent errors. */
export function casePipelinePollInterval(
  state: Pick<
    QueryState<{ run: Pick<PipelineRunResponse, "finished_at"> }, unknown>,
    "error" | "data"
  >,
): number | false {
  if (state.error && !isTransientApiError(state.error)) return false;
  return state.data?.run.finished_at ? false : PIPELINE_POLL_MS;
}

/** A case, its pipeline run, and latest checkpoint, refused if either belongs to another case. */
export async function fetchCasePipeline(pipelineId: string, caseId: string, signal?: AbortSignal) {
  const [run, caseRecord] = await Promise.all([
    getPipeline(pipelineId, { signal }),
    getCase(caseId, { signal }),
  ]);
  if (run.case_id !== caseId) throw new ApiError("The pipeline belongs to a different case.", 404);
  const checkpoint = run.latest_approval_id
    ? await getApproval(run.latest_approval_id, { signal })
    : null;
  if (checkpoint && checkpoint.case_id !== caseId) {
    throw new ApiError("The pipeline checkpoint belongs to a different case.", 404);
  }
  return { run, caseRecord, checkpoint };
}

/** Fetch immutable IDP json_report artifacts for a completed case without a Four-Eyes snapshot. */
export async function fetchCaseIdpReports(
  caseId: string,
  artifactIds: readonly string[],
  signal?: AbortSignal,
): Promise<MergedIdpReports> {
  const settled = await Promise.allSettled(
    artifactIds.map(async (id) => ({
      id,
      report: await downloadCaseArtifact(caseId, id, { signal }),
    })),
  );
  const reports = settled
    .filter(
      (entry): entry is PromiseFulfilledResult<{ id: string; report: unknown }> =>
        entry.status === "fulfilled",
    )
    .map((entry) => entry.value);
  return mergeIdpReportPayloads(reports);
}
