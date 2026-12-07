"use client";

import { coreClient, unwrapCore } from "@/lib/api/core-client";
import type {
  CoreWorkflow,
  CoreWorkflowDefinition,
  CoreWorkflowSummary,
  CoreSchema,
} from "@/lib/types";

export const WORKFLOWS_QUERY_KEY = ["core", "workflows"] as const;

export async function listWorkflows(signal?: AbortSignal): Promise<CoreWorkflowSummary[]> {
  return unwrapCore(await coreClient.GET("/v1/workflows", { signal }));
}

export async function saveCoreWorkflow(
  id: string,
  revision: number | null,
  name: string,
  definition: CoreWorkflowDefinition,
): Promise<CoreWorkflow> {
  if (revision === null) {
    return unwrapCore(
      await coreClient.POST("/v1/workflows", {
        body: { name, definition },
      }),
    );
  }
  return unwrapCore(
    await coreClient.PUT("/v1/workflows/{workflow_id}/draft", {
      params: { path: { workflow_id: id } },
      body: { name, definition, expected_revision: revision },
    }),
  );
}

export async function publishCoreWorkflow(
  id: string,
  revision: number,
): Promise<CoreSchema["WorkflowVersionResponse"]> {
  return unwrapCore(
    await coreClient.POST("/v1/workflows/{workflow_id}/publish", {
      params: { path: { workflow_id: id } },
      body: { expected_revision: revision },
    }),
  );
}

export async function duplicateCoreWorkflow(id: string, name: string): Promise<CoreWorkflow> {
  return unwrapCore(
    await coreClient.POST("/v1/workflows/{workflow_id}/duplicate", {
      params: { path: { workflow_id: id } },
      body: { name },
    }),
  );
}

export async function archiveCoreWorkflow(id: string): Promise<void> {
  unwrapCore(
    await coreClient.DELETE("/v1/workflows/{workflow_id}", {
      params: { path: { workflow_id: id } },
    }),
  );
}
