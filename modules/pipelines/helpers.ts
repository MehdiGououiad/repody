import type {
  ApprovalStatus,
  ApprovalTask,
  CaseArtifact,
  CaseRecord,
  CaseStatus,
  CaseSummaryItem,
  WorklistFilter,
} from "./types";

export function workflowSourceAssignments(
  artifacts: readonly Pick<CaseArtifact, "id" | "kind" | "position">[],
  templateIds: readonly (string | null)[],
) {
  const sources = new Map(
    artifacts
      .filter(({ kind }) => kind === "source_document")
      .map(({ position, id }) => [position, id]),
  );
  const documents = [];
  for (const [position, template_id] of templateIds.entries()) {
    const artifact_id = sources.get(position);
    if (!template_id || !artifact_id) return null;
    documents.push({ artifact_id, template_id });
  }
  return documents;
}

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

export type PipelineGlyphStatus = "waiting" | "running" | "passed" | "warning" | "failed";

export function evaluateFourEyesGuard(
  approval: Pick<ApprovalTask, "status" | "maker_sub">,
  currentActorSub: string | null | undefined,
): FourEyesGuard {
  const canMake = approval.status === "waiting_maker" || approval.status === "returned_to_maker";
  const isWaitingChecker = approval.status === "waiting_checker";
  const actor = currentActorSub?.trim() || "";
  const selfApprovalBlocked = Boolean(
    isWaitingChecker && approval.maker_sub && actor && approval.maker_sub === actor,
  );
  const canCheck = isWaitingChecker && !selfApprovalBlocked;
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
      return "passed";
    case "rejected":
    case "failed":
      return "failed";
    case "waiting_checker":
    case "returned_to_maker":
      return "warning";
    case "in_progress":
      return "running";
    default:
      return "waiting";
  }
}

export function statusToneClass(status: CaseStatus | ApprovalStatus | null | undefined): string {
  switch (status) {
    case "approved":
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
    item.status === "rejected" ||
    item.status === "failed"
  );
}

const FRAUD_ID_KEYS = ["fraud_analysis_id", "fraudAnalysisId", "fraudId"] as const;
const AUDIT_ID_KEYS = ["audit_id", "auditId", "fromAudit"] as const;

export function extractCrossModuleLinks(
  caseRecord: Pick<CaseRecord, "input_payload" | "artifacts">,
): CrossModuleLink[] {
  const seen = new Set<string>();
  const links: CrossModuleLink[] = [];
  const push = (kind: "fraud" | "idp", raw: unknown) => {
    if (typeof raw !== "string") return;
    const id = raw.trim();
    if (!id) return;
    const key = `${kind}:${id}`;
    if (seen.has(key)) return;
    seen.add(key);
    links.push({
      kind,
      id,
      href:
        kind === "fraud" ? `/fraud/${encodeURIComponent(id)}` : `/audits/${encodeURIComponent(id)}`,
    });
  };

  for (const key of FRAUD_ID_KEYS) push("fraud", caseRecord.input_payload[key]);
  for (const key of AUDIT_ID_KEYS) push("idp", caseRecord.input_payload[key]);

  return links;
}
