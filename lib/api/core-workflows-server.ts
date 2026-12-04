import "server-only";

import { cache } from "react";
import { fetchCoreServer } from "@/lib/api/core-server";
import type { components } from "@/lib/api/generated/core-schema";
import type { CoreWorkflow, CoreWorkflowSummary } from "@/lib/workflow/core-editor";
import { fetchEntitlements } from "@/modules/core/server-entitlements";

export const coreWorkflowActor = cache(async () => {
  const entitlement = await fetchEntitlements();
  if (!entitlement.coreEnabled || !entitlement.modules.includes("idp")) return null;
  return fetchCoreServer<components["schemas"]["ActorResponse"]>("/v1/platform/me");
});

export function readCoreWorkflow(id: string) {
  return fetchCoreServer<CoreWorkflow>(`/v1/workflows/${encodeURIComponent(id)}`);
}

export async function listCoreWorkflows() {
  const limit = 100;
  const workflows: CoreWorkflowSummary[] = [];
  for (let offset = 0; ; offset += limit) {
    const page = await fetchCoreServer<CoreWorkflowSummary[]>(
      `/v1/workflows?limit=${limit}&offset=${offset}`,
    );
    if (!page) return workflows;
    workflows.push(...page);
    if (page.length < limit) return workflows;
  }
}
