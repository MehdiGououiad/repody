export type FraudSeverity = "clean" | "low" | "medium" | "high" | "critical";

export type FraudAnalysisMode = "standalone" | "pre_check" | "post_verify";

export type ArtifactKind =
  | "source_document"
  | "page_preview"
  | "pdf_revision_diff"
  | "forensic_heatmap"
  | "browser_screenshot"
  | "playwright_trace"
  | "json_report";

export type ArtifactRef = {
  artifact_id: string;
  module: "core" | "idp" | "fraud" | "operator";
  kind: ArtifactKind;
  storage_key: string;
  sha256: string;
  mime_type: string;
  byte_size: number;
  source_artifact_id?: string | null;
  page?: number | null;
};

export type FraudFinding = {
  detector: string;
  tier: 1 | 2 | 3;
  code: string;
  severity: FraudSeverity;
  title: string;
  detail: string;
  page?: number | null;
  source_artifact_id?: string | null;
  bbox?: [number, number, number, number] | null;
  evidence_artifact_id?: string | null;
};

export type FraudAnalysis = {
  id: string;
  case_id: string | null;
  account_id: string | null;
  mode: FraudAnalysisMode;
  risk_score: number;
  severity: FraudSeverity;
  short_circuit_recommended: boolean;
  requires_four_eyes: boolean;
  findings: FraudFinding[];
  generated_artifacts: ArtifactRef[];
  source_filenames?: string[];
  explanation: string | null;
  created_at: string;
};

export type FraudAnalysisSummary = {
  id: string;
  case_id: string | null;
  mode: FraudAnalysisMode;
  created_at: string;
  source_filenames: string[];
  risk_score: number;
  severity: FraudSeverity;
  findings_count: number;
  short_circuit_recommended: boolean;
  requires_four_eyes: boolean;
  artifact_count: number;
};

export type FraudAnalysisListResponse = {
  items: FraudAnalysisSummary[];
  total: number;
  counts_by_severity: Record<FraudSeverity, number>;
  requires_four_eyes_count: number;
};

export type FraudListParams = {
  severity?: FraudSeverity | null;
  requiresFourEyes?: boolean | null;
  q?: string | null;
  limit?: number;
  offset?: number;
};
