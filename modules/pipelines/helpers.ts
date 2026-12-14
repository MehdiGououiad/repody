import type { PipelineRunResponse } from "@/lib/api/generated/core/model";
import type { Access } from "@/lib/types";
import type {
  ApprovalStatus,
  ApprovalTask,
  CaseRecord,
  CaseStatus,
  CaseSummaryItem,
  WorklistFilter,
} from "./types";

export type FourEyesGuard = {
  canMake: boolean;
  canCheck: boolean;
  selfApprovalBlocked: boolean;
};

export type FlattenedField = {
  path: string;
  value: unknown;
  displayValue: string;
};

export type CrossModuleLink = {
  kind: "fraud" | "idp";
  id: string;
  href: string;
};

export type PipelineGlyphStatus =
  | "waiting"
  | "running"
  | "passed"
  | "warning"
  | "failed"
  | "skipped";

export function evaluateFourEyesGuard(
  approval: Pick<ApprovalTask, "status" | "maker_sub">,
  { subject, permissions }: Pick<Access, "subject" | "permissions">,
): FourEyesGuard {
  const actor = subject?.trim();
  const maker = approval.maker_sub?.trim();
  const canMake =
    Boolean(actor) &&
    permissions.includes("approval:make") &&
    (approval.status === "waiting_maker" || approval.status === "returned_to_maker");
  const waiting = approval.status === "waiting_checker" && Boolean(actor && maker);
  const selfApprovalBlocked = waiting && actor === maker;
  const canCheck = waiting && !selfApprovalBlocked && permissions.includes("approval:check");
  return { canMake, canCheck, selfApprovalBlocked };
}

export function formatFieldValue(value: unknown): string {
  if (value === null || value === undefined) return "—";
  if (typeof value === "string") return value;
  if (typeof value === "number" || typeof value === "boolean") return String(value);
  return JSON.stringify(value);
}

export function parseOverrideValue(raw: string): unknown {
  const trimmed = raw.trim();
  if (!trimmed) return "";
  try {
    return JSON.parse(trimmed) as unknown;
  } catch {
    return raw;
  }
}

function isPlainRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

export type ExtractedMarkdown = {
  id: string;
  text: string;
};

export type MergedIdpReports = {
  payload: Record<string, unknown>;
  markdowns: ExtractedMarkdown[];
};

export function mergeIdpReportPayloads(
  reports: readonly { id: string; report: unknown }[],
): MergedIdpReports {
  const fieldSets: Record<string, unknown>[] = [];
  const markdowns: ExtractedMarkdown[] = [];

  for (const { id, report } of reports) {
    if (!isPlainRecord(report)) continue;
    const fields = report.fields;
    if (isPlainRecord(fields) && Object.keys(fields).length > 0) {
      fieldSets.push(fields);
    }
    const meta = report.meta;
    if (isPlainRecord(meta) && typeof meta.markdownText === "string") {
      const trimmed = meta.markdownText.trim();
      if (trimmed) markdowns.push({ id, text: trimmed });
    }
  }

  let payload: Record<string, unknown> = {};
  if (fieldSets.length === 1) {
    payload = fieldSets[0] ?? {};
  } else if (fieldSets.length > 1) {
    payload = Object.fromEntries(fieldSets.map((fields, idx) => [`document_${idx + 1}`, fields]));
  }
  return { payload, markdowns };
}

export function flattenPayload(
  payload: Record<string, unknown> | null | undefined,
  prefix = "",
): FlattenedField[] {
  if (!payload || !isPlainRecord(payload)) return [];
  const entries = Object.entries(payload);
  const rows: FlattenedField[] = [];
  for (const [key, value] of entries) {
    const path = prefix ? `${prefix}.${key}` : key;
    if (isPlainRecord(value)) {
      const nested = flattenPayload(value, path);
      if (nested.length > 0) {
        rows.push(...nested);
      } else {
        rows.push({ path, value, displayValue: "{}" });
      }
    } else {
      rows.push({ path, value, displayValue: formatFieldValue(value) });
    }
  }
  return rows;
}

export function caseStatusToGlyph(
  status: CaseStatus | ApprovalStatus | null | undefined,
): PipelineGlyphStatus {
  switch (status) {
    case "approved":
    case "completed":
      return "passed";
    case "rejected":
    case "failed":
      return "failed";
    case "waiting_checker":
    case "returned_to_maker":
      return "warning";
    case "in_progress":
      return "running";
    case "cancelled":
      return "skipped";
    default:
      return "waiting";
  }
}

export function statusToneClass(status: CaseStatus | ApprovalStatus | null | undefined): string {
  switch (status) {
    case "approved":
    case "completed":
      return "border-pass/40 bg-pass-wash text-pass-ink";
    case "rejected":
    case "failed":
      return "border-fail/40 bg-fail-wash text-fail-ink";
    case "waiting_checker":
    case "returned_to_maker":
      return "border-warn/40 bg-warn-wash text-warn-ink";
    case "in_progress":
      return "border-accent/40 bg-accent-wash text-accent-ink";
    default:
      return "border-line bg-selected text-ink-2";
  }
}

export function matchesWorklistFilter(
  item: Pick<CaseSummaryItem, "status" | "approval_status">,
  filter: WorklistFilter,
): boolean {
  if (filter === "all") return true;
  if (filter === "waiting_maker") {
    return (
      item.approval_status === "waiting_maker" ||
      item.approval_status === "returned_to_maker" ||
      item.status === "waiting_maker" ||
      item.status === "open"
    );
  }
  if (filter === "waiting_checker") {
    return item.approval_status === "waiting_checker" || item.status === "waiting_checker";
  }
  return (
    item.approval_status === "approved" ||
    item.approval_status === "rejected" ||
    item.status === "approved" ||
    item.status === "completed" ||
    item.status === "rejected" ||
    item.status === "failed"
  );
}

const FRAUD_ID_KEYS = ["fraud_analysis_id", "fraudAnalysisId", "fraudId"] as const;

export function extractCrossModuleLinks(
  caseRecord: Pick<CaseRecord, "input_payload" | "artifacts">,
): CrossModuleLink[] {
  const seen = new Set<string>();
  const links: CrossModuleLink[] = [];
  for (const key of FRAUD_ID_KEYS) {
    const raw = caseRecord.input_payload[key];
    if (typeof raw !== "string") continue;
    const id = raw.trim();
    if (!id || seen.has(id)) continue;
    seen.add(id);
    links.push({
      kind: "fraud",
      id,
      href: `/fraud/${encodeURIComponent(id)}`,
    });
  }
  return links;
}

export function newestCase(base: CaseRecord, candidate?: CaseRecord | null): CaseRecord {
  if (!candidate) return base;
  return candidate.updated_at >= base.updated_at ? candidate : base;
}

export function newestApproval(
  ...candidates: (ApprovalTask | null | undefined)[]
): ApprovalTask | null {
  let best: ApprovalTask | null = null;
  for (const candidate of candidates) {
    if (!candidate) continue;
    if (
      !best ||
      candidate.updated_at > best.updated_at ||
      (candidate.id !== best.id && candidate.updated_at >= best.updated_at)
    ) {
      best = candidate;
    }
  }
  return best;
}

export type DerivedPipelineStage = {
  index: number;
  kind: string;
  state: "completed" | "failed" | "active" | "pending";
};

export function isExtractionStageKind(kind: string | null | undefined): boolean {
  return kind === "idp_documents" || kind === "published_idp_workflow";
}

export function formatElapsedSeconds(totalSeconds: number): string {
  const safe = Math.max(0, Math.floor(totalSeconds));
  const hours = Math.floor(safe / 3600);
  const minutes = Math.floor((safe % 3600) / 60);
  const seconds = safe % 60;
  if (hours > 0) return `${hours}h ${String(minutes).padStart(2, "0")}m`;
  if (minutes > 0) return `${minutes}m ${String(seconds).padStart(2, "0")}s`;
  return `${seconds}s`;
}

export function derivePipelineStages(run: {
  stages: readonly { kind: string }[];
  stage_results: readonly Pick<
    PipelineRunResponse["stage_results"][number],
    "stage_index" | "status"
  >[];
  status: PipelineRunResponse["status"];
  current_stage_index: number | null;
}): DerivedPipelineStage[] {
  const resultByIndex = new Map(run.stage_results.map((item) => [item.stage_index, item]));
  const isActiveRun = run.status === "running" || run.status === "waiting_approval";
  const inferredActiveIndex =
    run.current_stage_index ??
    (isActiveRun ? run.stages.findIndex((_, idx) => !resultByIndex.has(idx)) : -1);

  return run.stages.map((stage, index) => {
    const completed = resultByIndex.get(index);
    if (completed) {
      return {
        index,
        kind: stage.kind,
        state: completed.status === "failed" ? "failed" : "completed",
      };
    }
    if (isActiveRun && index === inferredActiveIndex) {
      return { index, kind: stage.kind, state: "active" };
    }
    return { index, kind: stage.kind, state: "pending" };
  });
}
