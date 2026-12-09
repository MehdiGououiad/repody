"use client";

import { createWorkflow, updateWorkflow } from "@/lib/api/generated/core/workflows/workflows";
import type { CoreWorkflowDefinition } from "@/lib/types";

/** Save a builder draft: the first save creates the workflow, later ones update it at `revision`. */
export function saveCoreWorkflow(
  id: string,
  revision: number | null,
  name: string,
  definition: CoreWorkflowDefinition,
) {
  return revision === null
    ? createWorkflow({ name, definition })
    : updateWorkflow(id, { name, definition, expected_revision: revision });
}
