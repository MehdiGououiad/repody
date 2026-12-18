import type { PipelineRunResponse } from "@/lib/api/generated/core/model";
import type { Access } from "@/lib/types";
import type {
  ApprovalStatus,
  ApprovalTask,
  CaseRecord,
  CaseStatus,
  CaseSummaryItem,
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

/** What a person typed, as the kind of value it corrects: a text stays a text, an amount is read
 * as it is written here or in French (`1 234,50`). */
export function parseOverrideValue(raw: string, before?: unknown): unknown {
  const trimmed = raw.trim();
  if (!trimmed || typeof before === "string") return trimmed;
  if (typeof before === "number") {
    const amount = /^-?[\d\s]+([.,]\d+)?$/.test(trimmed)
      ? Number(trimmed.replace(/\s/g, "").replace(",", "."))
      : Number.NaN;
    if (!Number.isNaN(amount)) return amount;
  }
  try {
    return JSON.parse(trimmed) as unknown;
  } catch {
    return trimmed;
  }
}

/**
 * A correction as Core wants it. An extracted value goes as the reviewer typed it, because Core
 * reads it with the template's type and the workflow's country; only a list or a table is JSON.
 */
export function correctionValue(path: string, raw: string, before?: unknown): unknown {
  if (!path.startsWith("extracted_data.")) return parseOverrideValue(raw, before);
  const trimmed = raw.trim();
  if (typeof before === "string" || !/^[[{]/.test(trimmed)) return trimmed;
  return parseOverrideValue(trimmed);
}

function isPlainRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

export type ExtractedMarkdown = {
  id: string;
  text: string;
};

/** An extraction report, and the id of the document it read. */
export type IdpReport = { id: string; documentId?: string | null; report: unknown };

export type MergedIdpReports = {
  payload: Record<string, unknown>;
  markdowns: ExtractedMarkdown[];
};

/** Each report that has fields, under its path in a merged payload. */
function mergedDocuments(reports: readonly IdpReport[]) {
  const documents = reports.flatMap(({ report, documentId = null }) =>
    isPlainRecord(report) && isPlainRecord(report.fields) && Object.keys(report.fields).length > 0
      ? [{ report, documentId, fields: report.fields }]
      : [],
  );
  return documents.map((document, idx) => ({
    ...document,
    name: `document_${idx + 1}`,
    path: documents.length === 1 ? "" : `extracted_data.document_${idx + 1}`,
  }));
}

export function mergeIdpReportPayloads(reports: readonly IdpReport[]): MergedIdpReports {
  const markdowns: ExtractedMarkdown[] = [];
  for (const { id, report } of reports) {
    const meta = isPlainRecord(report) ? report.meta : null;
    if (isPlainRecord(meta) && typeof meta.markdownText === "string") {
      const trimmed = meta.markdownText.trim();
      if (trimmed) markdowns.push({ id, text: trimmed });
    }
  }

  const documents = mergedDocuments(reports);
  // Several documents are laid out as Core lays them out for a review.
  const payload =
    documents.length > 1
      ? { extracted_data: Object.fromEntries(documents.map(({ name, fields }) => [name, fields])) }
      : (documents[0]?.fields ?? {});
  return { payload, markdowns };
}

/** Set by Core on a pipeline's review. They point at the evidence and cannot be corrected. */
const REVIEW_EVIDENCE_FIELDS = ["idp_report_ids", "fraud_analysis_id"];

/** Every value by its dot-path, as Core's overrides name it. A list comes before its items. */
export function flattenPayload(payload: unknown, prefix = ""): FlattenedField[] {
  if (typeof payload !== "object" || payload === null) return [];
  return Object.entries(payload).flatMap(([key, value]: [string, unknown]) => {
    const path = prefix ? `${prefix}.${key}` : key;
    const nested = flattenPayload(value, path);
    if (nested.length > 0 && !Array.isArray(value)) return nested;
    return [{ path, value, displayValue: formatFieldValue(value) }, ...nested];
  });
}

/** The payload's values a reviewer can correct. */
export function reviewableFields(payload: Record<string, unknown> | null | undefined) {
  if (!payload) return [];
  return flattenPayload(
    Object.fromEntries(
      Object.entries(payload).filter(([key]) => !REVIEW_EVIDENCE_FIELDS.includes(key)),
    ),
  );
}

const REASON_MESSAGES = {
  sign: "checkSign",
  check_digits: "checkDigits",
  day_month: "checkDayMonth",
  missing: "checkMissing",
  required: "checkRequired",
} as const;

type CheckReason = keyof typeof REASON_MESSAGES;

function isReason(raw: unknown): raw is CheckReason {
  return typeof raw === "string" && Object.hasOwn(REASON_MESSAGES, raw);
}

/** One extracted value looked up in the text printed on its document. */
export type ValueCheck = {
  status: "confirmed" | "mismatch" | "not_checked";
  /** Why the value does not count as confirmed. */
  reason: CheckReason | null;
  /** The page that prints the value, when only one does. */
  page: number | null;
  /** The printed line, when there is only one. */
  box: ValueBox | null;
  documentId: string | null;
};

/** Left, top, right and bottom, as shares of the page's width and height. */
export type ValueBox = readonly [number, number, number, number];

export function isUnconfirmed(check: ValueCheck | undefined): boolean {
  return check !== undefined && check.status !== "confirmed";
}

/** The message that tells a reviewer what to look at. */
export function unconfirmedMessage({ status, reason }: ValueCheck) {
  if (reason) return REASON_MESSAGES[reason];
  return status === "mismatch" ? ("checkMismatch" as const) : ("checkNotChecked" as const);
}

function isBox(raw: unknown): raw is ValueBox {
  return Array.isArray(raw) && raw.length === 4 && raw.every((side) => typeof side === "number");
}

function parseCheck(raw: unknown, documentId: string | null): ValueCheck | null {
  if (!isPlainRecord(raw)) return null;
  const { status, reason, page, box } = raw;
  if (status !== "confirmed" && status !== "mismatch" && status !== "not_checked") return null;
  return {
    status,
    reason: isReason(reason) ? reason : null,
    page: typeof page === "number" ? page : null,
    box: isBox(box) ? box : null,
    documentId,
  };
}

/** The extraction reports a payload was built from: those its review names, else all. */
export function payloadReportIds(
  payload: Record<string, unknown> | null | undefined,
  caseReportIds: readonly string[],
): string[] {
  const named = payload?.idp_report_ids;
  if (!Array.isArray(named)) return [...caseReportIds];
  // Core lists its rule reports there too.
  return named.filter((id): id is string => caseReportIds.includes(id as string));
}

export type RuleResult = {
  ruleId: string;
  status: "passed" | "failed" | "skipped" | "error";
  action: "reject" | "flag";
  expression: string;
  left: string | null;
  right: string | null;
};

/** Core's own rule: a finished run whose case no person is reviewing or has decided. */
export function canRunAgain(
  run: Pick<PipelineRunResponse, "kind" | "finished_at">,
  caseRecord: Pick<CaseRecord, "status">,
  approval: Pick<ApprovalTask, "status"> | null,
): boolean {
  return (
    run.kind === "pipeline" &&
    run.finished_at !== null &&
    ["open", "failed", "rejected", "completed"].includes(caseRecord.status) &&
    (approval === null || approval.status === "approved" || approval.status === "cancelled")
  );
}

/** Whether the case's files can change: no person has started on it, so its run can be stopped. */
export function canChangeDocuments(
  run: Pick<PipelineRunResponse, "kind" | "status" | "finished_at">,
  caseRecord: Pick<CaseRecord, "status">,
  approval: Pick<ApprovalTask, "status"> | null,
): boolean {
  const waitsForMaker =
    run.kind === "pipeline" &&
    run.status === "waiting_approval" &&
    caseRecord.status === "waiting_maker" &&
    approval?.status === "waiting_maker";
  return waitsForMaker || canRunAgain(run, caseRecord, approval);
}

/** Whether the run read this document. One replaced since then still belongs to its results. */
export function readsDocument(run: Pick<PipelineRunResponse, "stages">, artifactId: string) {
  return run.stages.some(
    (stage) =>
      "documents" in stage && stage.documents.some((entry) => entry.artifact_id === artifactId),
  );
}

export type DocumentTemplate = { id: string; name: string };

/** The kinds of document the run reads, by the name its workflow gives them. */
export function readTemplates(run: Pick<PipelineRunResponse, "stages">): DocumentTemplate[] {
  const templates = new Map<string, DocumentTemplate>();
  for (const stage of run.stages) {
    if (!("documents" in stage)) continue;
    for (const { template } of stage.documents) {
      templates.set(template.id, { id: template.id, name: template.documentType || template.id });
    }
  }
  return [...templates.values()];
}

/** Where the values of a document start on the page. */
export function valuesAnchor(document: string) {
  return `values-${encodeURIComponent(document)}`;
}

/** The report of the rules the run's last extraction was checked with. */
export function ruleReportId(run: Pick<PipelineRunResponse, "stage_results">): string | null {
  const reports = (run.stage_results ?? []).flatMap(({ output }) =>
    isPlainRecord(output?.rule_report) ? [output.rule_report.artifact_id] : [],
  );
  const last = reports.at(-1);
  return typeof last === "string" ? last : null;
}

export type SplitCase = { caseId: string; name: string; first: number; last: number };

/** The cases started for the invoices of the run's file, when it held several. ``whole``: every
 * invoice has one, so the file keeps no values of its own: they mixed its invoices. */
export function splitCases(run: Pick<PipelineRunResponse, "stage_results">): {
  cases: SplitCase[];
  whole: boolean;
} {
  const stage = (run.stage_results ?? []).find(({ output }) => Array.isArray(output?.split_into));
  const parts = (stage?.output?.split_into ?? []) as unknown[];
  const cases = parts.flatMap((part) => {
    if (!isPlainRecord(part)) return [];
    const { case_id: caseId, external_ref: name, first_page: first, last_page: last } = part;
    return typeof caseId === "string" &&
      typeof name === "string" &&
      typeof first === "number" &&
      typeof last === "number"
      ? [{ caseId, name, first, last }]
      : [];
  });
  return { cases, whole: stage?.status === "passed" };
}

export function parseRuleResults(report: unknown): RuleResult[] {
  if (!isPlainRecord(report) || !Array.isArray(report.results)) return [];
  return report.results.flatMap((raw: unknown) => {
    if (!isPlainRecord(raw)) return [];
    const { ruleId, status, action, expression } = raw;
    const { left, right } = isPlainRecord(raw.evaluated) ? raw.evaluated : {};
    if (typeof ruleId !== "string") return [];
    if (status !== "passed" && status !== "failed" && status !== "skipped" && status !== "error") {
      return [];
    }
    return [
      {
        ruleId,
        status,
        action: action === "flag" ? ("flag" as const) : ("reject" as const),
        expression: typeof expression === "string" ? expression : ruleId,
        left: typeof left === "string" ? left : null,
        right: typeof right === "string" ? right : null,
      },
    ];
  });
}

/** A rule that says no, or could not be computed: a person must say why they go on. */
export function isRuleAgainst({ status }: Pick<RuleResult, "status">): boolean {
  return status === "failed" || status === "error";
}

/** The names people gave the run's rules, by id. */
export function ruleNames(run: Pick<PipelineRunResponse, "stages">): Map<string, string> {
  return new Map(
    run.stages.flatMap((stage) =>
      "rules" in stage ? (stage.rules ?? []).map(({ id, name }) => [id, name ?? ""] as const) : [],
    ),
  );
}

/** The documents whose last pages were not read, with how many pages were. */
export function partlyReadDocuments(reports: readonly IdpReport[]) {
  return reports.flatMap(({ id, report }) => {
    const meta = isPlainRecord(report) ? report.meta : null;
    if (!isPlainRecord(meta)) return [];
    const { pagesSent: read, pagesRendered: total } = meta;
    if (typeof read !== "number" || typeof total !== "number" || read >= total) return [];
    return [{ id, read, total }];
  });
}

/** The files that are another kind of document than their template expects, with that kind. */
export function unexpectedKinds(reports: readonly IdpReport[]) {
  return reports.flatMap(({ id, report, documentId }) => {
    const meta = isPlainRecord(report) ? report.meta : null;
    const kind = isPlainRecord(meta) ? meta.otherKind : null;
    return typeof kind === "string" ? [{ id, documentId, kind }] : [];
  });
}

/** The files that hold several invoices. */
export function bundledInvoices(reports: readonly IdpReport[]) {
  return reports.flatMap(({ id, report, documentId }) => {
    const meta = isPlainRecord(report) ? report.meta : null;
    const count = isPlainRecord(meta) ? meta.invoiceCount : null;
    return typeof count === "number" && count > 1 ? [{ id, documentId }] : [];
  });
}

/** Each report with the path its fields have in the payload. */
function locateReports(
  payload: Record<string, unknown>,
  reportIds: readonly string[],
  reports: readonly IdpReport[],
) {
  const extracted = payload.extracted_data;
  if (!Array.isArray(payload.idp_report_ids) || !isPlainRecord(extracted)) {
    return mergedDocuments(reports);
  }
  // Core names each document `<type>_<position>` and keeps the last extraction stage's fields,
  // whose reports are the last ones listed.
  const positions = Object.keys(extracted)
    .flatMap((key) => {
      const position = Number(/_(\d+)$/.exec(key)?.[1]);
      return position > 0 ? [{ key, position }] : [];
    })
    .toSorted((one, other) => one.position - other.position);
  const stageIds = reportIds.slice(-positions.length);
  return positions.flatMap(({ key, position }) => {
    const found = reports.find(({ id }) => id === stageIds[position - 1]);
    if (!found || !isPlainRecord(found.report)) return [];
    const { report, documentId = null } = found;
    return [{ report, documentId, path: `extracted_data.${key}` }];
  });
}

/** The rows as the documents list them: a saved review keeps its values but not their order. */
export function inDocumentOrder(
  rows: readonly FlattenedField[],
  payload: Record<string, unknown> | null | undefined,
  reportIds: readonly string[],
  reports: readonly IdpReport[],
): FlattenedField[] {
  const order = new Map<string, number>();
  for (const { report, path: prefix } of locateReports(payload ?? {}, reportIds, reports)) {
    for (const { path } of flattenPayload(report.fields)) {
      order.set(prefix ? `${prefix}.${path}` : path, order.size);
    }
  }
  const place = ({ path }: FlattenedField) => order.get(path) ?? order.size;
  return rows.toSorted((one, other) => place(one) - place(other));
}

/** The items of a list, with the fields they have as columns. */
export type LineTable = {
  name: string;
  columns: string[];
  items: { index: string; cells: Map<string, FlattenedField> }[];
};

type NamedRow = { row: FlattenedField; name: string };

/** A document's rows, the items of each list together where its first one is. */
export function groupLines(rows: readonly NamedRow[]): (NamedRow | { lines: LineTable })[] {
  const tables = new Map<string, LineTable>();
  return rows.flatMap<NamedRow | { lines: LineTable }>((item) => {
    const [, name, index, column] = /^(.+?)\.(\d+)\.(.+)$/.exec(item.name) ?? [];
    if (!name || !index || !column) return [item];
    const known = tables.get(name);
    const lines = known ?? { name, columns: [], items: [] };
    tables.set(name, lines);
    if (!lines.columns.includes(column)) lines.columns.push(column);
    let line = lines.items.find((other) => other.index === index);
    if (!line) {
      line = { index, cells: new Map() };
      lines.items.push(line);
    }
    line.cells.set(column, item.row);
    return known ? [] : [{ lines }];
  });
}

/**
 * The check of each payload value, by its dot-path. A check speaks about the value that was
 * extracted: once a reviewer corrects the value, it has none.
 */
export function checksByPath(
  payload: Record<string, unknown> | null | undefined,
  reportIds: readonly string[],
  reports: readonly IdpReport[],
  /** Keep the corrected values too, to show where the document prints what was read. */
  withCorrected = false,
): Map<string, ValueCheck> {
  const checks = new Map<string, ValueCheck>();
  if (!payload) return checks;
  const current = new Map(flattenPayload(payload).map((row) => [row.path, row.value]));
  for (const { report, documentId, path: prefix } of locateReports(payload, reportIds, reports)) {
    if (!isPlainRecord(report.checks)) continue;
    const extracted = new Map(flattenPayload(report.fields).map((row) => [row.path, row.value]));
    for (const [key, raw] of Object.entries(report.checks)) {
      const check = parseCheck(raw, documentId);
      const field = key.replaceAll(/\[(\d+)\]/g, ".$1");
      const path = prefix ? `${prefix}.${field}` : field;
      const asRead = current.get(path) === extracted.get(field);
      if (check && extracted.has(field) && (asRead || withCorrected)) {
        checks.set(path, check);
      }
    }
  }
  return checks;
}

export type ValueLocation = {
  check: ValueCheck;
  documentId: string;
  page: number | null;
  /** The other values of its list row on that page, to look beside when it is not printed. */
  rowBoxes: ValueBox[];
};

/** Where to look on the document for a checked value. */
export function locateValue(
  checks: ReadonlyMap<string, ValueCheck>,
  path: string | null | undefined,
): ValueLocation | null {
  const check = path ? checks.get(path) : undefined;
  if (!path || !check?.documentId) return null;
  const { documentId } = check;
  const row = /^.*\.\d+\./.exec(path)?.[0];
  const beside = row
    ? [...checks].flatMap(([other, { page, box }]) =>
        other.startsWith(row) && page !== null && box ? [{ page, box }] : [],
      )
    : [];
  const page = check.page ?? beside[0]?.page ?? null;
  const rowBoxes = isUnconfirmed(check)
    ? beside.filter((item) => item.page === page).map(({ box }) => box)
    : [];
  return { check, documentId, page, rowBoxes };
}

const EXTRACTED_PATH = /^extracted_data\.([^.]+)\.(.+)$/;

/** A path's document, as the extraction named it, and the field inside it. */
export function splitDocumentPath(path: string): { document: string | null; name: string } {
  const [, document = null, name = path] = EXTRACTED_PATH.exec(path) ?? [];
  return { document, name };
}

/** `bulletin_de_paie_1` as people read it: `Bulletin de paie 1`. */
export function documentLabel(name: string): string {
  const words = name.replaceAll("_", " ");
  return words.charAt(0).toUpperCase() + words.slice(1);
}

/** The extraction's name of each document, by the document's id. */
export function documentNames(checks: ReadonlyMap<string, ValueCheck>): Map<string, string> {
  return new Map(
    [...checks].flatMap(([path, { documentId }]) => {
      const { document } = splitDocumentPath(path);
      return documentId && document ? [[documentId, document] as const] : [];
    }),
  );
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

/** A case sent back by the Checker waits for a Maker again: say that it came back. */
export function shownStatus({
  status,
  approval_status,
}: Pick<CaseSummaryItem, "status" | "approval_status">): CaseStatus | ApprovalStatus {
  return status === "waiting_maker" && approval_status === "returned_to_maker"
    ? "returned_to_maker"
    : status;
}

const FRAUD_ID_KEYS = ["fraud_analysis_id", "fraudAnalysisId", "fraudId"] as const;

/** The fraud analyses the case, or its review, refers to. */
export function extractCrossModuleLinks(
  ...payloads: (Record<string, unknown> | undefined)[]
): CrossModuleLink[] {
  const seen = new Set<string>();
  const links: CrossModuleLink[] = [];
  for (const raw of payloads.flatMap((payload) => FRAUD_ID_KEYS.map((key) => payload?.[key]))) {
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

/** The name a stored file was sent or written with. */
export function artifactName({
  storage_key,
}: Pick<CaseRecord["artifacts"][number], "storage_key">) {
  return storage_key.slice(storage_key.lastIndexOf("/") + 1);
}
