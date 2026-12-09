import type { FraudAnalysisDetail, FraudAnalysisSummary } from "@/lib/api/generated/core/model";

export type {
  ArtifactRef,
  FraudAnalysisSummary,
  FraudFinding,
} from "@/lib/api/generated/core/model";
export type FraudAnalysis = FraudAnalysisDetail;
export type FraudSeverity = FraudAnalysisSummary["severity"];
