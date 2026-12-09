import type {
  ApprovalTaskResponse,
  CaseResponse,
  CheckerDecisionRequest,
  StartPipelineRequest,
} from "@/lib/api/generated/core/model";

export type {
  ArtifactResponse as CaseArtifact,
  AuditChainVerificationResponse as AuditChainVerification,
  AuditEventResponse as AuditEventRecord,
  CaseListResponse,
  CaseResponse as CaseRecord,
  CaseSummaryOut as CaseSummaryItem,
  ApprovalTaskResponse as ApprovalTask,
  PipelineRunResponse as PipelineRun,
  PlatformSummaryResponse as PlatformSummary,
} from "@/lib/api/generated/core/model";

export type CaseStatus = CaseResponse["status"];
export type ApprovalStatus = ApprovalTaskResponse["status"];
export type FourEyesDecision = CheckerDecisionRequest["decision"];
export type WorklistFilter = "all" | "waiting_maker" | "waiting_checker" | "resolved";
export type PipelineStageInput = StartPipelineRequest["stages"][number];
