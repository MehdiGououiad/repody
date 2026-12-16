"use client";

import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { getListCasesQueryOptions } from "@/lib/api/generated/core/cases/cases";
import { getListFraudAnalysesQueryOptions } from "@/lib/api/generated/core/fraud/fraud";
import { getGetPlatformSummaryQueryOptions } from "@/lib/api/generated/core/platform/platform";

export type { CaseSummaryOut as CoreCaseListItem } from "@/lib/api/generated/core/model";

const LIVE_MS = 15_000;

/** The shell's live counters: refreshed every 15 s, and left alone once Core answers with an error. */
const live = {
  staleTime: 10_000,
  refetchInterval: (query: { state: { status: string } }) =>
    query.state.status === "error" ? false : LIVE_MS,
  retry: false,
} as const;

export function usePlatformSummary(enabled: boolean) {
  return useQuery({ ...getGetPlatformSummaryQueryOptions(), ...live, enabled });
}

export function useFraudSummary(enabled: boolean) {
  return useQuery({ ...getListFraudAnalysesQueryOptions({ limit: 1 }), ...live, enabled });
}

export function useRecentFraudAnalyses(enabled: boolean, limit = 6) {
  return useQuery({ ...getListFraudAnalysesQueryOptions({ limit }), ...live, enabled });
}

/** The latest cases, or the latest that `q` finds in their reference or their documents. */
export function useRecentCases(enabled: boolean, limit = 6, q?: string) {
  return useQuery({
    ...getListCasesQueryOptions({ limit, q: q || undefined }),
    ...live,
    enabled,
    placeholderData: keepPreviousData,
  });
}
