import type { components } from "@/lib/api/generated/core-schema";

export type CaseStatus =
  | "open"
  | "in_progress"
  | "waiting_maker"
  | "waiting_checker"
  | "approved"
  | "rejected"
  | "failed";

export type ApprovalStatus =
  | "waiting_maker"
  | "waiting_checker"
  | "approved"
  | "rejected"
  | "returned_to_maker";

export type FourEyesDecision = "approved" | "rejected" | "returned_to_maker";

export type WorklistFilter = "all" | "waiting_maker" | "waiting_checker" | "resolved";

export type CaseArtifact = components["schemas"]["ArtifactResponse"];

export type CaseRecord = {
  id: string;
  account_id: string | null;
  external_ref: string | null;
  input_payload: Record<string, unknown>;
  status: CaseStatus;
  created_by: string;
  created_at: string;
  updated_at: string;
  artifacts: CaseArtifact[];
};

export type CaseSummaryItem = {
  id: string;
  account_id: string | null;
  external_ref: string | null;
  status: CaseStatus;
  created_by: string;
  created_at: string;
  updated_at: string;
  artifact_count: number;
  approval_id: string | null;
  approval_status: ApprovalStatus | null;
};

export type CaseListResponse = {
  items: CaseSummaryItem[];
  total: number;
};

export type PlatformSummary = {
  total_cases: number;
  pending_maker: number;
  waiting_checker: number;
  approved: number;
  rejected: number;
  returned_to_maker: number;
  audit_events_total: number;
  license_status: "active" | "grace" | "expired" | "invalid" | "unconfigured";
};

export type AuditEventRecord = {
  seq: number;
  id: string;
  actor_sub: string;
  account_id: string | null;
  module: string;
  action: string;
  resource_id: string;
  detail: Record<string, unknown>;
  prev_hash: string;
  event_hash: string;
  created_at: string;
};

export type FieldOverrideRecord = {
  id: string;
  case_id: string;
  approval_task_id: string;
  field_path: string;
  before_value: unknown;
  after_value: unknown;
  actor_sub: string;
  reason: string;
  created_at: string;
};

export type ApprovalTask = {
  id: string;
  case_id: string;
  stage_name: string;
  status: ApprovalStatus;
  payload_snapshot: Record<string, unknown>;
  payload_sha256: string;
  maker_sub: string | null;
  maker_note: string;
  maker_decided_at: string | null;
  checker_sub: string | null;
  checker_note: string;
  checker_decided_at: string | null;
  created_at: string;
  updated_at: string;
  overrides: FieldOverrideRecord[];
};

export type PipelineStageInput =
  | { kind: "fraud_pre_check"; short_circuit_on_critical?: boolean }
  | { kind: "idp"; workflow_id: string }
  | components["schemas"]["IdpWorkflowStageRequest"]
  | components["schemas"]["IdpDocumentsStage-Input"]
  | { kind: "fraud_post_verify" }
  | { kind: "four_eyes_gate"; approval_id?: string | null; stage_name?: string };

export type PipelineRun = {
  id: string;
  case_id: string;
  stages: Array<Record<string, unknown>>;
  status: string;
  hatchet_run_id: string | null;
  latest_approval_id?: string | null;
  stage_results?: PipelineStageResult[];
  created_at: string;
  finished_at: string | null;
};

type PipelineStageResult =
  | { kind: "idp"; position: number; idp_run_id: string }
  | {
      kind: "fraud_scan" | "fraud_pre_check" | "fraud_post_verify";
      position: number;
      analysis_id: string;
    }
  | { kind: "four_eyes_gate"; position: number; approval_id: string };

export type AuditChainVerification = {
  valid: boolean;
  checked_count: number;
  first_broken_id: string | null;
};

export type IdpWorkflowOption = {
  id: string;
  name: string;
  status: string;
};
