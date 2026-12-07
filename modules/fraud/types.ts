import type { CoreSchema } from "@/lib/types";

export type FraudSeverity = CoreSchema["FraudAnalysisSummary"]["severity"];
export type ArtifactRef = CoreSchema["ArtifactRef"];
export type FraudFinding = CoreSchema["FraudFinding"];
export type FraudAnalysis = CoreSchema["FraudAnalysisDetail"];
export type FraudAnalysisSummary = CoreSchema["FraudAnalysisSummary"];
export type FraudAnalysisListResponse = CoreSchema["FraudAnalysisListResponse"];

export type FraudListParams = {
  severity?: FraudSeverity | null;
  requiresFourEyes?: boolean | null;
  q?: string | null;
  limit?: number;
  offset?: number;
};
