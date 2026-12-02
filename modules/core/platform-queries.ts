"use client";

import { useQuery } from "@tanstack/react-query";
import { coreFetchJson } from "@/lib/api/core-fetch";
import type { LicenseStatus } from "./entitlements";

const LIVE_MS = 15_000;

export type PlatformSummary = {
  total_cases: number;
  pending_maker: number;
  waiting_checker: number;
  approved: number;
  rejected: number;
  returned_to_maker: number;
  audit_events_total: number;
  license_status: LicenseStatus;
};

export type CoreCaseListItem = {
  id: string;
  account_id: string | null;
  external_ref: string | null;
  status:
    | "open"
    | "in_progress"
    | "waiting_maker"
    | "waiting_checker"
    | "approved"
    | "rejected"
    | "failed";
  created_by: string;
  created_at: string;
  updated_at: string;
  artifact_count: number;
  approval_id: string | null;
  approval_status:
    | "waiting_maker"
    | "waiting_checker"
    | "approved"
    | "rejected"
    | "returned_to_maker"
    | null;
};

type CoreCasesResponse = {
  items: CoreCaseListItem[];
  total: number;
};

export type FraudSeverity = "clean" | "low" | "medium" | "high" | "critical";

export type FraudAnalysisListItem = {
  id: string;
  case_id: string | null;
  mode: "standalone" | "pre_check" | "post_verify";
  created_at: string;
  source_filenames: string[];
  risk_score: number;
  severity: FraudSeverity;
  findings_count: number;
  short_circuit_recommended: boolean;
  requires_four_eyes: boolean;
  artifact_count: number;
};

export type FraudAnalysesResponse = {
  items: FraudAnalysisListItem[];
  total: number;
  counts_by_severity: Record<FraudSeverity, number>;
  requires_four_eyes_count: number;
};

export type CoreAuditChainVerification = {
  valid: boolean;
  checked_count: number;
  first_broken_id: string | null;
};

export function fetchPlatformSummary(): Promise<PlatformSummary> {
  return coreFetchJson<PlatformSummary>("/api/core/v1/platform/summary");
}

export function fetchFraudAnalyses(limit: number): Promise<FraudAnalysesResponse> {
  return coreFetchJson<FraudAnalysesResponse>(`/api/core/v1/fraud/analyses?limit=${limit}`);
}

export function verifyCoreAuditChain(): Promise<CoreAuditChainVerification> {
  return coreFetchJson<CoreAuditChainVerification>("/api/core/v1/audit-events/verify");
}

export function usePlatformSummary(enabled: boolean) {
  return useQuery({
    queryKey: ["core", "platform-summary"],
    queryFn: fetchPlatformSummary,
    staleTime: 10_000,
    refetchInterval: (query) => (query.state.status === "error" ? false : LIVE_MS),
    retry: false,
    enabled,
  });
}

export function useFraudSummary(enabled: boolean) {
  return useQuery({
    queryKey: ["fraud", "analyses-summary", 1],
    queryFn: () => fetchFraudAnalyses(1),
    staleTime: 10_000,
    refetchInterval: (query) => (query.state.status === "error" ? false : LIVE_MS),
    retry: false,
    enabled,
  });
}

export function useRecentFraudAnalyses(enabled: boolean, limit = 6) {
  return useQuery({
    queryKey: ["fraud", "analyses-recent", limit],
    queryFn: () => fetchFraudAnalyses(limit),
    staleTime: 10_000,
    refetchInterval: (query) => (query.state.status === "error" ? false : LIVE_MS),
    retry: false,
    enabled,
  });
}

export function useRecentCases(enabled: boolean, limit = 6) {
  return useQuery({
    queryKey: ["core", "cases-recent", limit],
    queryFn: () => coreFetchJson<CoreCasesResponse>(`/api/core/v1/cases?limit=${limit}`),
    staleTime: 10_000,
    refetchInterval: (query) => (query.state.status === "error" ? false : LIVE_MS),
    retry: false,
    enabled,
  });
}
