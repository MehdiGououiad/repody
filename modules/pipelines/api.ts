import { getApproval } from "@/lib/api/generated/core/approvals/approvals";
import { createCase, uploadCase } from "@/lib/api/generated/core/cases/cases";
import { getPipeline } from "@/lib/api/generated/core/pipelines/pipelines";
import { listWorkflows } from "@/lib/api/generated/core/workflows/workflows";
import type { CreateCaseRequest, WorkflowSummary } from "@/lib/api/generated/core/model";

const WORKFLOW_PAGE = 100;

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

/** A case's pipeline run and its latest checkpoint, refused if either belongs to another case. */
export async function fetchCasePipeline(pipelineId: string, caseId: string, signal?: AbortSignal) {
  const run = await getPipeline(pipelineId, { signal });
  if (run.case_id !== caseId) throw new Error("The pipeline belongs to a different case.");
  const checkpoint = run.latest_approval_id
    ? await getApproval(run.latest_approval_id, { signal })
    : null;
  if (checkpoint && checkpoint.case_id !== caseId) {
    throw new Error("The pipeline checkpoint belongs to a different case.");
  }
  return { run, checkpoint };
}
