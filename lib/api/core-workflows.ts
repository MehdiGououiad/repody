import { coreFetchJson } from "@/lib/api/core-fetch";
import type { CoreWorkflow, CoreWorkflowDefinition } from "@/lib/workflow/core-editor";

function write<T>(path: string, method: "POST" | "PUT", data: object) {
  return coreFetchJson<T>(`/api/core/v1/workflows${path}`, {
    method,
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(data),
  });
}

export function saveCoreWorkflow(
  id: string,
  revision: number | null,
  name: string,
  definition: CoreWorkflowDefinition,
) {
  return revision === null
    ? write<CoreWorkflow>("", "POST", { name, definition })
    : write<CoreWorkflow>(`/${encodeURIComponent(id)}/draft`, "PUT", {
        name,
        definition,
        expected_revision: revision,
      });
}

export function publishCoreWorkflow(id: string, revision: number) {
  return write<{ version: number }>(`/${encodeURIComponent(id)}/publish`, "POST", {
    expected_revision: revision,
  });
}
