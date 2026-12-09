import { describe, expect, test } from "bun:test";
import {
  caseStatusToGlyph,
  evaluateFourEyesGuard,
  extractCrossModuleLinks,
  flattenPayload,
  formatFieldValue,
  matchesWorklistFilter,
  parseOverrideValue,
  statusToneClass,
  workflowSourceAssignments,
} from "./helpers";

describe("four-eyes guard", () => {
  test("blocks Checker approval when actor equals Maker", () => {
    expect(evaluateFourEyesGuard({ status: "waiting_maker", maker_sub: null }, "alice")).toEqual({
      canMake: true,
      canCheck: false,
      selfApprovalBlocked: false,
    });

    expect(
      evaluateFourEyesGuard({ status: "waiting_checker", maker_sub: "alice" }, "alice"),
    ).toEqual({
      canMake: false,
      canCheck: false,
      selfApprovalBlocked: true,
    });

    expect(evaluateFourEyesGuard({ status: "waiting_checker", maker_sub: "alice" }, "bob")).toEqual(
      {
        canMake: false,
        canCheck: true,
        selfApprovalBlocked: false,
      },
    );

    expect(evaluateFourEyesGuard({ status: "approved", maker_sub: "alice" }, "bob")).toEqual({
      canMake: false,
      canCheck: false,
      selfApprovalBlocked: false,
    });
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
});

describe("workflow source assignments", () => {
  test("matches each template to the uploaded position even if artifact order changes", () => {
    expect(
      workflowSourceAssignments(
        [
          { id: "receipt", kind: "source_document", position: 1 },
          { id: "preview", kind: "page_preview", position: 0 },
          { id: "invoice", kind: "source_document", position: 0 },
        ],
        ["invoice-template", "receipt-template"],
      ),
    ).toEqual([
      { artifact_id: "invoice", template_id: "invoice-template" },
      { artifact_id: "receipt", template_id: "receipt-template" },
    ]);
  });

  test("rejects missing assignments and upload positions", () => {
    const artifacts = [{ id: "invoice", kind: "source_document", position: 0 }] as const;
    expect(workflowSourceAssignments(artifacts, [null])).toBeNull();
    expect(
      workflowSourceAssignments(artifacts, ["invoice-template", "receipt-template"]),
    ).toBeNull();
  });
});
