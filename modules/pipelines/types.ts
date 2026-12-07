import type { CoreSchema } from "@/lib/types";

export type CaseStatus = CoreSchema["CaseResponse"]["status"];
export type ApprovalStatus = CoreSchema["ApprovalTaskResponse"]["status"];
export type FourEyesDecision = CoreSchema["CheckerDecisionRequest"]["decision"];
export type WorklistFilter = "all" | "waiting_maker" | "waiting_checker" | "resolved";

export type CaseArtifact = CoreSchema["ArtifactResponse"];
export type CaseRecord = CoreSchema["CaseResponse"];
export type CaseSummaryItem = CoreSchema["CaseSummaryOut"];
export type CaseListResponse = CoreSchema["CaseListResponse"];
export type PlatformSummary = CoreSchema["PlatformSummaryResponse"];
export type AuditEventRecord = CoreSchema["AuditEventResponse"];
export type ApprovalTask = CoreSchema["ApprovalTaskResponse"];
export type PipelineStageInput = CoreSchema["StartPipelineRequest"]["stages"][number];
export type PipelineRun = CoreSchema["PipelineRunResponse"];
export type AuditChainVerification = CoreSchema["AuditChainVerificationResponse"];
