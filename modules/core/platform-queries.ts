"use client";

import { useQuery } from "@tanstack/react-query";
import { coreClient, unwrapCore } from "@/lib/api/core-client";
import type { CoreSchema } from "@/lib/types";

const LIVE_MS = 15_000;

export type PlatformSummary = CoreSchema["PlatformSummaryResponse"];
export type CoreCaseListItem = CoreSchema["CaseSummaryOut"];
export type FraudSeverity = CoreSchema["FraudAnalysisSummary"]["severity"];
export type FraudAnalysesResponse = CoreSchema["FraudAnalysisListResponse"];
export type CoreAuditChainVerification = CoreSchema["AuditChainVerificationResponse"];

export async function fetchPlatformSummary(signal?: AbortSignal): Promise<PlatformSummary> {
  return unwrapCore(await coreClient.GET("/v1/platform/summary", { signal }));
}

export async function fetchFraudAnalyses(
  limit: number,
  signal?: AbortSignal,
): Promise<FraudAnalysesResponse> {
  return unwrapCore(
    await coreClient.GET("/v1/fraud/analyses", {
      params: { query: { limit } },
      signal,
    }),
  );
}

export async function verifyCoreAuditChain(
  signal?: AbortSignal,
): Promise<CoreAuditChainVerification> {
  return unwrapCore(await coreClient.GET("/v1/audit-events/verify", { signal }));
}

export function usePlatformSummary(enabled: boolean) {
  return useQuery({
    queryKey: ["core", "platform-summary"],
    queryFn: ({ signal }) => fetchPlatformSummary(signal),
    staleTime: 10_000,
    refetchInterval: (query) => (query.state.status === "error" ? false : LIVE_MS),
    retry: false,
    enabled,
  });
}

export function useFraudSummary(enabled: boolean) {
  return useQuery({
    queryKey: ["fraud", "analyses-summary", 1],
    queryFn: ({ signal }) => fetchFraudAnalyses(1, signal),
    staleTime: 10_000,
    refetchInterval: (query) => (query.state.status === "error" ? false : LIVE_MS),
    retry: false,
    enabled,
  });
}

export function useRecentFraudAnalyses(enabled: boolean, limit = 6) {
  return useQuery({
    queryKey: ["fraud", "analyses-recent", limit],
    queryFn: ({ signal }) => fetchFraudAnalyses(limit, signal),
    staleTime: 10_000,
    refetchInterval: (query) => (query.state.status === "error" ? false : LIVE_MS),
    retry: false,
    enabled,
  });
}

export function useRecentCases(enabled: boolean, limit = 6) {
  return useQuery({
    queryKey: ["core", "cases-recent", limit],
    queryFn: async ({ signal }) =>
      unwrapCore(
        await coreClient.GET("/v1/cases", {
          params: { query: { limit } },
          signal,
        }),
      ),
    staleTime: 10_000,
    refetchInterval: (query) => (query.state.status === "error" ? false : LIVE_MS),
    retry: false,
    enabled,
  });
}
