import type { Permission } from "@/lib/types";
import { ApiError } from "@/lib/api/api-error";
import { describe, expect, test } from "bun:test";
import { casePipelinePollInterval } from "./api";
import { parseAcceptedLaunchPath } from "./launch-intent";
import {
  caseStatusToGlyph,
  derivePipelineStages,
  evaluateFourEyesGuard,
  extractCrossModuleLinks,
  flattenPayload,
  formatElapsedSeconds,
  formatFieldValue,
  isExtractionStageKind,
  matchesWorklistFilter,
  mergeIdpReportPayloads,
  newestApproval,
  newestCase,
  parseOverrideValue,
  statusToneClass,
} from "./helpers";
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
    ]);
  });

  test("returns empty list for empty or nullish payload", () => {
    expect(flattenPayload({})).toEqual([]);
    expect(flattenPayload(null)).toEqual([]);
    expect(flattenPayload(undefined)).toEqual([]);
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

  test("filters worklist items into maker, checker, and resolved buckets", () => {
    const openItem = { status: "open" as const, approval_status: null };
    const returnedItem = {
      status: "waiting_maker" as const,
      approval_status: "returned_to_maker" as const,
    };
    const checkerItem = {
      status: "waiting_checker" as const,
      approval_status: "waiting_checker" as const,
    };
    const approvedItem = { status: "approved" as const, approval_status: "approved" as const };
    const failedItem = { status: "failed" as const, approval_status: null };

    expect(matchesWorklistFilter(openItem, "all")).toBe(true);
    expect(matchesWorklistFilter(openItem, "waiting_maker")).toBe(true);
    expect(matchesWorklistFilter(returnedItem, "waiting_maker")).toBe(true);
    expect(matchesWorklistFilter(checkerItem, "waiting_maker")).toBe(false);

    expect(matchesWorklistFilter(checkerItem, "waiting_checker")).toBe(true);
    expect(matchesWorklistFilter(returnedItem, "waiting_checker")).toBe(false);

    expect(matchesWorklistFilter(approvedItem, "resolved")).toBe(true);
    expect(matchesWorklistFilter(failedItem, "resolved")).toBe(true);
    expect(matchesWorklistFilter(checkerItem, "resolved")).toBe(false);
  });

  test("extracts deduplicated cross-module deep links from case payload", () => {
    expect(
      extractCrossModuleLinks({
        input_payload: {
          fraudAnalysisId: "frd_123",
          fraud_analysis_id: "frd_123",
        },
        artifacts: [],
      }),
    ).toEqual([{ kind: "fraud", id: "frd_123", href: "/fraud/frd_123" }]);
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
        document_1: { total_amount: 1200 },
        document_2: { debit_amount: 450 },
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
