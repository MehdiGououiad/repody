"use client";

import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { dequal } from "dequal";
import { useMemo } from "react";
import { useDebounce } from "use-debounce";
import { $api } from "@/lib/api/browser";
import { coreFetchJson } from "@/lib/api/core-fetch";
import type { DocumentDef, RuleCheck, WorkflowRule } from "@/lib/types";

const DEBOUNCE_MS = 400;

/** API feedback on the draft rules (what blocks saving, each condition as text), by rule id.
 * The query key is the draft itself, so an unchanged draft is never checked twice. */
export function useRuleValidation(
  documents: DocumentDef[],
  rules: WorkflowRule[],
  core: boolean,
): Record<string, RuleCheck> {
  const [body] = useDebounce(
    useMemo(() => ({ documents, rules }), [documents, rules]),
    DEBOUNCE_MS,
    { equalityFn: dequal },
  );
  const legacy = $api.useQuery(
    "post",
    "/v1/workflows/check-rules",
    { body },
    {
      enabled: !core && body.rules.length > 0,
      placeholderData: keepPreviousData,
      staleTime: Number.POSITIVE_INFINITY,
      retry: false,
    },
  );
  const coreQuery = useQuery({
    queryKey: ["core-workflow-rule-check", body],
    queryFn: ({ signal }) =>
      coreFetchJson<{ rules: RuleCheck[] }>("/api/core/v1/workflows/check-rules", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
        signal,
      }),
    enabled: core && body.rules.length > 0,
    placeholderData: keepPreviousData,
    staleTime: Number.POSITIVE_INFINITY,
    retry: false,
  });
  const { data } = core ? coreQuery : legacy;
  return useMemo(
    () => (rules.length && data ? Object.fromEntries(data.rules.map((r) => [r.ruleId, r])) : {}),
    [data, rules.length],
  );
}
