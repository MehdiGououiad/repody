"use client";

import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { dequal } from "dequal";
import { useMemo } from "react";
import { useDebounce } from "use-debounce";
import { coreClient, unwrapCore } from "@/lib/api/core-client";
import type { DocumentDef, RuleCheck, WorkflowRule } from "@/lib/types";

const DEBOUNCE_MS = 400;

/**
 * Core API feedback on draft rules (blocking issues + readable condition summaries), keyed by rule ID.
 * The query key is the debounced draft itself, so an unchanged draft is never checked twice.
 */
export function useRuleValidation(
  documents: DocumentDef[],
  rules: WorkflowRule[],
): Record<string, RuleCheck> {
  const [body] = useDebounce(
    useMemo(() => ({ documents, rules }), [documents, rules]),
    DEBOUNCE_MS,
    { equalityFn: dequal },
  );
  const { data } = useQuery({
    queryKey: ["core", "workflows", "check-rules", body] as const,
    queryFn: async ({ signal }) =>
      unwrapCore(await coreClient.POST("/v1/workflows/check-rules", { body, signal })),
    enabled: body.rules.length > 0,
    placeholderData: keepPreviousData,
    staleTime: Number.POSITIVE_INFINITY,
    retry: false,
  });
  return useMemo(
    () => (rules.length && data ? Object.fromEntries(data.rules.map((r) => [r.ruleId, r])) : {}),
    [data, rules.length],
  );
}
