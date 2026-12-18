import type { Permission } from "@/lib/types";
import { ApiError } from "@/lib/api/api-error";
import { describe, expect, test } from "bun:test";
import { casePipelinePollInterval } from "./api";
import { parseAcceptedLaunchPath } from "./launch-intent";
import {
  canChangeDocuments,
  canRunAgain,
  caseStatusToGlyph,
  checksByPath,
  correctionValue,
  derivePipelineStages,
  documentLabel,
  documentNames,
  evaluateFourEyesGuard,
  extractCrossModuleLinks,
  flattenPayload,
  formatElapsedSeconds,
  formatFieldValue,
  isExtractionStageKind,
  locateValue,
  groupLines,
  inDocumentOrder,
  shownStatus,
  mergeIdpReportPayloads,
  newestApproval,
  newestCase,
  parseOverrideValue,
  parseRuleResults,
  partlyReadDocuments,
  bundledInvoices,
  splitCases,
  unexpectedKinds,
  payloadReportIds,
  reviewableFields,
  ruleNames,
  ruleReportId,
  statusToneClass,
  unconfirmedMessage,
  type RuleResult,
  type ValueBox,
  type ValueCheck,
} from "./helpers";
import type { PipelineRunResponse } from "@/lib/api/generated/core/model";
import type { ApprovalTask, CaseRecord } from "./types";

describe("four-eyes guard", () => {
  const review = { status: "waiting_checker", maker_sub: "alice" } as const;
  const maker = { status: "waiting_maker", maker_sub: null } as const;

  test("requires the capability for the active step", () => {
    expect(
      evaluateFourEyesGuard(maker, { subject: "alice", permissions: ["approval:make"] }).canMake,
    ).toBe(true);
    expect(
      evaluateFourEyesGuard(
        { ...maker, status: "returned_to_maker" },
        { subject: "alice", permissions: ["approval:make"] },
      ).canMake,
    ).toBe(true);
    expect(
      evaluateFourEyesGuard(maker, { subject: "bob", permissions: ["approval:check"] }).canMake,
    ).toBe(false);
    expect(
      evaluateFourEyesGuard(review, { subject: "bob", permissions: ["approval:make"] }).canCheck,
    ).toBe(false);
    expect(
      evaluateFourEyesGuard(review, { subject: "bob", permissions: ["approval:check"] }).canCheck,
    ).toBe(true);
  });

  test("denies viewers, missing identities, self-review and terminal decisions", () => {
    for (const subject of [null, " ", "alice", "bob"]) {
      const viewer = { subject, permissions: [] };
      expect(evaluateFourEyesGuard(maker, viewer).canMake).toBe(false);
      expect(evaluateFourEyesGuard(review, viewer).canCheck).toBe(false);
    }
    const permissions: Permission[] = ["approval:make", "approval:check"];
    for (const subject of [null, " "]) {
      expect(evaluateFourEyesGuard(maker, { subject, permissions }).canMake).toBe(false);
      expect(evaluateFourEyesGuard(review, { subject, permissions }).canCheck).toBe(false);
    }
    expect(evaluateFourEyesGuard(review, { subject: "alice", permissions })).toEqual({
      canMake: false,
      canCheck: false,
      selfApprovalBlocked: true,
    });
    const other = { subject: "bob", permissions };
    expect(evaluateFourEyesGuard({ ...review, maker_sub: null }, other).canCheck).toBe(false);
    expect(evaluateFourEyesGuard({ ...review, status: "approved" }, other).canCheck).toBe(false);
  });
});

describe("flattenPayload", () => {
  test("extracts nested dot-paths in order and handles arrays and nulls", () => {
    const result = flattenPayload({
      invoice: {
        number: "INV-2026-42",
        total: 1250.5,
        verified: true,
        notes: null,
        meta: {},
      },
      tags: ["priority", "wire"],
    });

    expect(result).toEqual([
      { path: "invoice.number", value: "INV-2026-42", displayValue: "INV-2026-42" },
      { path: "invoice.total", value: 1250.5, displayValue: "1250.5" },
      { path: "invoice.verified", value: true, displayValue: "true" },
      { path: "invoice.notes", value: null, displayValue: "—" },
      { path: "invoice.meta", value: {}, displayValue: "{}" },
      { path: "tags", value: ["priority", "wire"], displayValue: '["priority","wire"]' },
      { path: "tags.0", value: "priority", displayValue: "priority" },
      { path: "tags.1", value: "wire", displayValue: "wire" },
    ]);
  });

  test("returns empty list for empty or nullish payload", () => {
    expect(flattenPayload({})).toEqual([]);
    expect(flattenPayload(null)).toEqual([]);
    expect(flattenPayload(undefined)).toEqual([]);
  });
});

describe("value checks", () => {
  const nowhere = { page: null, box: null };
  const invoice = {
    id: "art-invoice",
    documentId: "doc-1",
    report: {
      fields: { total: 1418.9, "seller.id": "FR1", line_items: [{ qty: 2, unit_price: 494.15 }] },
      checks: {
        total: { status: "confirmed", source: "ocr", page: 2, box: [0.7, 0.8, 0.8, 0.82] },
        "seller.id": { status: "confirmed", source: "ocr", page: null, box: null },
        "line_items[0].unit_price": { status: "mismatch", source: null, page: null, box: null },
      },
    },
  };
  const receipt = {
    id: "art-receipt",
    report: { fields: { total: 12 }, checks: { total: { status: "not_checked", page: null } } },
  };
  const snapshot = {
    idp_report_ids: ["art-earlier", "art-invoice", "art-receipt", "rules-1"],
    // Postgres does not keep the order of an object's keys.
    extracted_data: { receipt_2: receipt.report.fields, invoice_1: invoice.report.fields },
  };
  const ids = payloadReportIds(snapshot, ["art-receipt", "art-invoice", "art-earlier"]);

  test("puts each check on its value's override path, whatever the order", () => {
    expect(ids).toEqual(["art-earlier", "art-invoice", "art-receipt"]);
    expect(Object.fromEntries(checksByPath(snapshot, ids, [receipt, invoice]))).toEqual({
      "extracted_data.invoice_1.total": {
        status: "confirmed",
        reason: null,
        page: 2,
        box: [0.7, 0.8, 0.8, 0.82],
        documentId: "doc-1",
      },
      "extracted_data.invoice_1.seller.id": {
        status: "confirmed",
        reason: null,
        ...nowhere,
        documentId: "doc-1",
      },
      "extracted_data.invoice_1.line_items.0.unit_price": {
        status: "mismatch",
        reason: null,
        ...nowhere,
        documentId: "doc-1",
      },
      "extracted_data.receipt_2.total": {
        status: "not_checked",
        reason: null,
        ...nowhere,
        documentId: null,
      },
    });
  });

  test("keeps the other document's checks when one report did not load", () => {
    expect([...checksByPath(snapshot, ids, [receipt]).keys()]).toEqual([
      "extracted_data.receipt_2.total",
    ]);
  });

  test("says why a printed value is not confirmed", () => {
    const check = { status: "mismatch", page: null, box: null };
    const report = {
      fields: {
        total: 170.21,
        iban: "FR27514868827",
        due: "2025-05-11",
        account: null,
        number: null,
        date: "2025-01-01",
      },
      checks: {
        total: { ...check, reason: "sign" },
        iban: { ...check, reason: "check_digits" },
        due: { ...check, reason: "day_month" },
        account: { ...check, reason: "missing" },
        number: { ...check, status: "not_checked", reason: "required" },
        date: { ...check, reason: "a later version's" },
      },
    };
    const checks = checksByPath(report.fields, [], [{ id: "art-1", report }]);
    expect([...checks.values()].map(unconfirmedMessage)).toEqual([
      "checkSign",
      "checkDigits",
      "checkDayMonth",
      "checkMissing",
      "checkRequired",
      "checkMismatch",
    ]);
  });

  test("finds the rules of the run's last extraction and what they compared", () => {
    const result = (id: string) => ({ output: id ? { rule_report: { artifact_id: id } } : {} });
    const run = {
      stage_results: [result("rules-1"), result("rules-2"), result("")],
      stages: [{ kind: "idp_documents", rules: [{ id: "r1", name: "Total" }] }, { kind: "x" }],
    } as unknown as PipelineRunResponse;
    expect(ruleReportId(run)).toBe("rules-2");
    expect(ruleReportId({ stage_results: [] })).toBeNull();
    expect(ruleNames(run).get("r1")).toBe("Total");
    const failed = { ruleId: "r1", status: "failed", action: "reject", expression: "a == b" };
    expect(
      parseRuleResults({
        results: [{ ...failed, evaluated: { left: "1", right: "2" } }, { status: "failed" }],
      }),
    ).toEqual([{ ...failed, left: "1", right: "2" } as RuleResult]);
    expect(parseRuleResults(null)).toEqual([]);
  });

  test("offers to run again until a person reviews or decides the case", () => {
    const run = { kind: "pipeline", finished_at: "2026-12-15T10:00:00Z" } as const;
    expect(canRunAgain(run, { status: "failed" }, null)).toBe(true);
    expect(canRunAgain(run, { status: "open" }, { status: "cancelled" })).toBe(true);
    expect(canRunAgain(run, { status: "rejected" }, { status: "approved" })).toBe(true);
    expect(canRunAgain(run, { status: "rejected" }, { status: "rejected" })).toBe(false);
    expect(canRunAgain(run, { status: "failed" }, { status: "waiting_maker" })).toBe(false);
    expect(canRunAgain(run, { status: "approved" }, { status: "approved" })).toBe(false);
    expect(canRunAgain({ ...run, finished_at: null }, { status: "open" }, null)).toBe(false);
  });

  test("names a document the way people read it", () => {
    expect(documentLabel("bulletin_de_paie_1")).toBe("Bulletin de paie 1");
  });

  test("changes the files of a case until a person has started on it", () => {
    const waiting = { kind: "pipeline", status: "waiting_approval", finished_at: null } as const;
    const maker = { status: "waiting_maker" } as const;
    expect(canChangeDocuments(waiting, maker, maker)).toBe(true);
    const checker = { status: "waiting_checker" } as const;
    expect(canChangeDocuments(waiting, checker, checker)).toBe(false);
    expect(canChangeDocuments({ ...waiting, status: "running" }, maker, null)).toBe(false);
    const done = { ...waiting, status: "done", finished_at: "2026-12-15T10:00:00Z" } as const;
    expect(canChangeDocuments(done, { status: "completed" }, null)).toBe(true);
  });

  test("tells which documents were not read to the end", () => {
    const read = (id: string, pagesSent: number, pagesRendered: number) => ({
      id,
      report: { fields: {}, meta: { pagesSent, pagesRendered } },
    });
    expect(partlyReadDocuments([read("a", 30, 250), read("b", 2, 2), invoice])).toEqual([
      { id: "a", read: 30, total: 250 },
    ]);
  });

  test("tells which documents are another kind than expected", () => {
    const read = (id: string, otherKind: string | null) => ({
      id,
      documentId: `doc-${id}`,
      report: { fields: {}, meta: { otherKind } },
    });
    expect(unexpectedKinds([read("a", null), read("b", "payslip"), invoice])).toEqual([
      { id: "b", documentId: "doc-b", kind: "payslip" },
    ]);
  });

  test("tells which files hold several invoices", () => {
    const read = (id: string, invoiceCount: number | null) => ({
      id,
      documentId: `doc-${id}`,
      report: { fields: {}, meta: { invoiceCount } },
    });
    expect(
      bundledInvoices([read("a", null), read("one", 1), read("zero", 0), read("b", 20), invoice]),
    ).toEqual([{ id: "b", documentId: "doc-b" }]);
  });

  test("lists the cases a file was split into", () => {
    const part = { case_id: "c-1", external_ref: "scan · 1/2", first_page: 1, last_page: 2 };
    const run = (status: "passed" | "warning", output: Record<string, unknown>) => ({
      stage_results: [{ stage_index: 1, stage_kind: "published_idp_workflow", status, output }],
    });
    const found = { caseId: "c-1", name: "scan · 1/2", first: 1, last: 2 };
    expect(splitCases(run("passed", { split_into: [part] }) as never)).toEqual({
      cases: [found],
      whole: true,
    });
    expect(splitCases(run("warning", { split_into: [part, null] }) as never)).toEqual({
      cases: [found],
      whole: false,
    });
    expect(splitCases(run("passed", {}) as never)).toEqual({ cases: [], whole: false });
  });

  test("drops the check of a corrected value", () => {
    const corrected = {
      ...snapshot,
      extracted_data: { invoice_1: { ...invoice.report.fields, total: 1400 }, receipt_2: {} },
    };
    expect(
      checksByPath(corrected, ids, [invoice, receipt]).has("extracted_data.invoice_1.total"),
    ).toBe(false);
  });

  test("reads a merged payload, and reports without checks", () => {
    const one = mergeIdpReportPayloads([invoice]).payload;
    expect(checksByPath(one, ["art-invoice"], [invoice]).get("line_items.0.unit_price")).toEqual({
      status: "mismatch",
      reason: null,
      ...nowhere,
      documentId: "doc-1",
    });
    const two = mergeIdpReportPayloads([invoice, receipt]).payload;
    expect(checksByPath(two, [], [invoice, receipt]).has("extracted_data.document_2.total")).toBe(
      true,
    );
    const old = { id: "old", report: { fields: { total: 1 } } };
    expect(checksByPath({ total: 1 }, ["old"], [old, { id: "bad", report: "x" }]).size).toBe(0);
  });

  test("does not offer Core's evidence references for correction", () => {
    expect(reviewableFields({ ...snapshot, extracted_data: {}, note: "x" })).toEqual([
      { path: "extracted_data", value: {}, displayValue: "{}" },
      { path: "note", value: "x", displayValue: "x" },
    ]);
  });

  test("locates a value, or the rest of its row when the document does not print it", () => {
    const at = (page: number | null, box: ValueBox | null, status = "confirmed") =>
      ({ status, page, box, documentId: "doc-1" }) as ValueCheck;
    const [qty, total, below]: ValueBox[] = [
      [0.1, 0.4, 0.2, 0.42],
      [0.8, 0.4, 0.9, 0.42],
      [0.8, 0.5, 0.9, 0.52],
    ];
    const checks = new Map([
      ["extracted_data.invoice_1.date", at(1, null)],
      ["extracted_data.invoice_1.lines.0.qty", at(2, qty ?? null)],
      ["extracted_data.invoice_1.lines.0.price", at(null, null, "mismatch")],
      ["extracted_data.invoice_1.lines.0.total", at(2, total ?? null)],
      ["extracted_data.invoice_1.lines.10.total", at(3, below ?? null)],
      ["extracted_data.invoice_1.tax", at(null, null, "mismatch")],
    ]);
    const find = (name: string) => {
      const found = locateValue(checks, `extracted_data.invoice_1.${name}`);
      return [found?.page, found?.rowBoxes];
    };
    expect(find("lines.0.price")).toEqual([2, [qty, total]]);
    expect(find("lines.0.total")).toEqual([2, []]);
    expect(find("date")).toEqual([1, []]);
    expect(find("tax")).toEqual([null, []]);
    expect(locateValue(checks, "extracted_data.invoice_1.currency")).toBeNull();
    expect(locateValue(checks, null)).toBeNull();
    expect([...documentNames(checks)]).toEqual([["doc-1", "invoice_1"]]);
  });
});

describe("value formatting and override parsing", () => {
  test("formats primitives and structured values", () => {
    expect(formatFieldValue(null)).toBe("—");
    expect(formatFieldValue(undefined)).toBe("—");
    expect(formatFieldValue("EUR")).toBe("EUR");
    expect(formatFieldValue(42)).toBe("42");
    expect(formatFieldValue(false)).toBe("false");
    expect(formatFieldValue([1, 2])).toBe("[1,2]");
  });

  test("parses JSON literals and preserves plain strings", () => {
    expect(parseOverrideValue("1050.5")).toBe(1050.5);
    expect(parseOverrideValue("true")).toBe(true);
    expect(parseOverrideValue('{"currency":"EUR"}')).toEqual({ currency: "EUR" });
    expect(parseOverrideValue("IBAN-FR76")).toBe("IBAN-FR76");
    expect(parseOverrideValue("   ")).toBe("");
    expect(parseOverrideValue("1 234,50", 12)).toBe(1234.5);
    expect(parseOverrideValue("1\u202f234,5", 12)).toBe(1234.5);
    expect(parseOverrideValue("12 EUR", 12)).toBe("12 EUR");
    expect(parseOverrideValue("00123456789012345678", "FR76")).toBe("00123456789012345678");
    expect(parseOverrideValue("2026", "2025")).toBe("2026");
  });
});

describe("correctionValue", () => {
  test("sends an extracted value as typed, for Core to read with its template", () => {
    expect(correctionValue("extracted_data.invoice_1.total", "1 234,50", 12)).toBe("1 234,50");
    expect(correctionValue("extracted_data.invoice_1.number", "00123", null)).toBe("00123");
    expect(correctionValue("extracted_data.invoice_1.number", "[12]", "[13]")).toBe("[12]");
  });

  test("sends a list or a table as JSON", () => {
    expect(correctionValue("extracted_data.invoice_1.codes", "[1, 2]", [1])).toEqual([1, 2]);
  });

  test("keeps the type of a value outside the extraction", () => {
    expect(correctionValue("amount", "12", 1)).toBe(12);
  });
});

describe("status mapping and worklist filtering", () => {
  test("maps case and approval statuses to glyph and tone classes", () => {
    expect(caseStatusToGlyph("approved")).toBe("passed");
    expect(caseStatusToGlyph("completed")).toBe("passed");
    expect(caseStatusToGlyph("rejected")).toBe("failed");
    expect(caseStatusToGlyph("failed")).toBe("failed");
    expect(caseStatusToGlyph("waiting_checker")).toBe("warning");
    expect(caseStatusToGlyph("returned_to_maker")).toBe("warning");
    expect(caseStatusToGlyph("in_progress")).toBe("running");
    expect(caseStatusToGlyph("waiting_maker")).toBe("waiting");
    expect(caseStatusToGlyph("open")).toBe("waiting");
    expect(caseStatusToGlyph("cancelled")).toBe("skipped");

    expect(statusToneClass("approved")).toContain("bg-pass-wash");
    expect(statusToneClass("rejected")).toContain("bg-fail-wash");
    expect(statusToneClass("waiting_checker")).toContain("bg-warn-wash");
    expect(statusToneClass("in_progress")).toContain("bg-accent-wash");
    expect(statusToneClass("open")).toContain("bg-selected");
  });

  test("says when a case came back from the Checker", () => {
    expect(shownStatus({ status: "waiting_maker", approval_status: "returned_to_maker" })).toBe(
      "returned_to_maker",
    );
    // A case run again since has a new state.
    expect(shownStatus({ status: "in_progress", approval_status: "returned_to_maker" })).toBe(
      "in_progress",
    );
    expect(shownStatus({ status: "failed", approval_status: null })).toBe("failed");
  });

  test("extracts deduplicated cross-module deep links from case payload", () => {
    expect(
      extractCrossModuleLinks({
        fraudAnalysisId: "frd_123",
        fraud_analysis_id: "frd_123",
      }),
    ).toEqual([{ kind: "fraud", id: "frd_123", href: "/fraud/frd_123" }]);
    expect(
      extractCrossModuleLinks({}, { fraud_analysis_id: "frd_9" }).map((link) => link.href),
    ).toEqual(["/fraud/frd_9"]);
    expect(extractCrossModuleLinks({}, undefined)).toEqual([]);
  });

  test("polls pipelines across transient outages and stops on finish or permanent errors", () => {
    expect(casePipelinePollInterval({ data: undefined, error: null })).toBe(5_000);
    expect(casePipelinePollInterval({ data: undefined, error: new TypeError("Offline") })).toBe(
      5_000,
    );
    expect(casePipelinePollInterval({ data: undefined, error: new ApiError("Busy", 503) })).toBe(
      5_000,
    );
    expect(casePipelinePollInterval({ data: undefined, error: new ApiError("Missing", 404) })).toBe(
      false,
    );
    expect(
      casePipelinePollInterval({
        data: { run: { finished_at: "2026-12-14T01:00:00Z" } },
        error: null,
      }),
    ).toBe(false);
  });

  test("keeps the newest case and approval snapshots by updated_at", () => {
    const olderCase = {
      id: "case-1",
      updated_at: "2026-12-14T01:00:00Z",
      status: "open",
    } as CaseRecord;
    const newerCase = {
      id: "case-1",
      updated_at: "2026-12-14T01:01:00Z",
      status: "waiting_maker",
    } as CaseRecord;
    expect(newestCase(olderCase, newerCase)).toBe(newerCase);
    expect(newestCase(newerCase, olderCase)).toBe(newerCase);

    const oldAppr = { id: "appr-1", updated_at: "2026-12-14T01:00:00Z" } as ApprovalTask;
    const updatedAppr = { id: "appr-1", updated_at: "2026-12-14T01:02:00Z" } as ApprovalTask;
    const nextAppr = { id: "appr-2", updated_at: "2026-12-14T01:02:00Z" } as ApprovalTask;
    expect(newestApproval(oldAppr, updatedAppr)).toBe(updatedAppr);
    expect(newestApproval(updatedAppr, nextAppr)).toBe(nextAppr);
  });

  test("merges single and multi-document IDP report artifacts with optional markdown", () => {
    expect(
      mergeIdpReportPayloads([
        {
          id: "art-1",
          report: {
            fields: { net_pay: 2450.5, employee_name: "Alice" },
            meta: { markdownText: null },
          },
        },
      ]),
    ).toEqual({
      payload: { net_pay: 2450.5, employee_name: "Alice" },
      markdowns: [],
    });

    expect(
      mergeIdpReportPayloads([
        { id: "art-1", report: { fields: { total_amount: 1200 }, meta: {} } },
        {
          id: "art-2",
          report: {
            fields: { debit_amount: 450 },
            meta: { markdownText: "  # Statement\n450 MAD  " },
          },
        },
      ]),
    ).toEqual({
      payload: {
        extracted_data: {
          document_1: { total_amount: 1200 },
          document_2: { debit_amount: 450 },
        },
      },
      markdowns: [{ id: "art-2", text: "# Statement\n450 MAD" }],
    });

    expect(
      mergeIdpReportPayloads([
        { id: "art-3", report: { fields: {}, meta: { markdownText: "# فاتورة" } } },
        { id: "art-4", report: null },
        { id: "art-5", report: "bad" },
      ]),
    ).toEqual({
      payload: {},
      markdowns: [{ id: "art-3", text: "# فاتورة" }],
    });
  });

  test("accepts only safe case and pipeline paths", () => {
    expect(parseAcceptedLaunchPath("/cases/case-1")).toBe("/cases/case-1");
    expect(parseAcceptedLaunchPath("/cases/case-1?pipelineId=pipe-9")).toBe(
      "/cases/case-1?pipelineId=pipe-9",
    );
    expect(parseAcceptedLaunchPath("https://evil.example/cases/case-1")).toBeNull();
    expect(parseAcceptedLaunchPath("/cases/../admin")).toBeNull();
    expect(parseAcceptedLaunchPath("javascript:alert(1)")).toBeNull();
  });

  test("formats elapsed durations and derives live pipeline stage progress", () => {
    expect(formatElapsedSeconds(-3)).toBe("0s");
    expect(formatElapsedSeconds(42)).toBe("42s");
    expect(formatElapsedSeconds(125)).toBe("2m 05s");
    expect(formatElapsedSeconds(3665)).toBe("1h 01m");

    expect(isExtractionStageKind("idp_documents")).toBe(true);
    expect(isExtractionStageKind("published_idp_workflow")).toBe(true);
    expect(isExtractionStageKind("fraud_pre_check")).toBe(false);
    expect(isExtractionStageKind(null)).toBe(false);

    const stages = [{ kind: "fraud_pre_check" }, { kind: "published_idp_workflow" }];
    expect(
      derivePipelineStages({
        stages,
        stage_results: [],
        status: "queued",
        current_stage_index: null,
      }),
    ).toEqual([
      { index: 0, kind: "fraud_pre_check", state: "pending" },
      { index: 1, kind: "published_idp_workflow", state: "pending" },
    ]);

    expect(
      derivePipelineStages({
        stages,
        stage_results: [{ stage_index: 0, status: "completed" }],
        status: "running",
        current_stage_index: 1,
      }),
    ).toEqual([
      { index: 0, kind: "fraud_pre_check", state: "completed" },
      { index: 1, kind: "published_idp_workflow", state: "active" },
    ]);
  });
});

describe("fields as the document lists them", () => {
  const report = {
    fields: {
      supplier: "ACME",
      lines: [
        { label: "Paper", amount: 12 },
        { label: "Ink", vat: 20, amount: 30 },
      ],
      total: 42,
    },
  };
  const reports = [{ id: "r1", documentId: "a1", report }];
  // What the database gives back: the same values in its own order.
  const saved = {
    idp_report_ids: ["r1"],
    extracted_data: {
      invoice_1: {
        lines: [
          { amount: 12, label: "Paper" },
          { vat: 20, label: "Ink", amount: 30 },
        ],
        total: 42,
        added: "by hand",
        supplier: "ACME",
      },
    },
  };

  test("puts a saved review back in the order of its documents", () => {
    const rows = flattenPayload({ extracted_data: saved.extracted_data });
    const ordered = inDocumentOrder(rows, saved, ["r1"], reports).map(({ path }) =>
      path.replace("extracted_data.invoice_1.", ""),
    );
    expect(ordered).toEqual([
      "supplier",
      "lines",
      "lines.0.label",
      "lines.0.amount",
      "lines.1.label",
      "lines.1.vat",
      "lines.1.amount",
      "total",
      "added",
    ]);
  });

  test("shows a list as one table, where it stands among the fields", () => {
    const named = flattenPayload(report.fields)
      .filter(({ value }) => !Array.isArray(value))
      .map((row) => ({ row, name: row.path }));
    const [first, table, last] = groupLines(named);
    expect(first).toMatchObject({ name: "supplier" });
    expect(last).toMatchObject({ name: "total" });
    if (!table || !("lines" in table)) throw new Error("no table");
    expect(table.lines.columns).toEqual(["label", "amount", "vat"]);
    expect(table.lines.items.map(({ cells }) => cells.get("vat")?.value)).toEqual([undefined, 20]);
  });
});
