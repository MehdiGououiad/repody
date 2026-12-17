import { describe, expect, test } from "bun:test";
import {
  artifactImageUrl,
  findingMatchesPage,
  formatSourceLabel,
  FRAUD_SEVERITIES,
  matchEvidencePage,
  normalizeBboxToPercent,
  previewPages,
  severityBadgeClass,
  severityToGlyph,
  severityToMeterTone,
  shortAnalysisId,
  totalSeverityCount,
  validateExtractedJson,
} from "./helpers";
import { sortFindingsBySeverity } from "@/lib/fraud/finding-text";
import type { ArtifactRef, FraudFinding } from "./types";

/** A finding that points at no page, box or field. */
const UNLOCATED = {
  page: null,
  bbox: null,
  source_artifact_id: null,
  field_path: null,
  evidence_data: null,
} as const;

describe("fraud helpers", () => {
  test("sortFindingsBySeverity puts the worst finding first", () => {
    const sample: FraudFinding[] = [
      {
        ...UNLOCATED,
        detector: "pdf_structure",
        code: "LOW_1",
        severity: "low",
        title: "Low",
        detail: "Detail",
        signal_class: "contextual",
        signal_family: "pdf_structure",
        confidence: 0.7,
      },
      {
        ...UNLOCATED,
        detector: "pdf_revision_diff",
        code: "CRIT_1",
        severity: "critical",
        title: "Crit",
        detail: "Detail",
        signal_class: "hard",
        signal_family: "revision",
        confidence: 0.99,
      },
      {
        ...UNLOCATED,
        detector: "visual_classical",
        code: "HIGH_3",
        severity: "high",
        title: "High",
        detail: "Detail",
        signal_class: "corroborating",
        signal_family: "ela",
        confidence: 0.85,
      },
    ];

    const sorted = sortFindingsBySeverity(sample);
    expect(sorted.map((f) => f.code)).toEqual(["CRIT_1", "HIGH_3", "LOW_1"]);
  });

  test("normalizeBboxToPercent clamps normalized bounds and builds artifact URL", () => {
    expect(normalizeBboxToPercent([0.1, 0.25, 0.6, 0.75])).toEqual({
      left: "10.00%",
      top: "25.00%",
      width: "50.00%",
      height: "50.00%",
    });
    expect(artifactImageUrl("frd-1", "art-2")).toBe(
      "/api/core/v1/fraud/analyses/frd-1/artifacts/art-2",
    );
  });

  test("severityToMeterTone, severityToGlyph, and severityBadgeClass map all severities accessibly", () => {
    expect(FRAUD_SEVERITIES).toEqual(["critical", "high", "medium", "low", "clean"]);
    expect(severityToMeterTone("clean")).toBe("pass");
    expect(severityToMeterTone("low")).toBe("neutral");
    expect(severityToMeterTone("medium")).toBe("warn");
    expect(severityToMeterTone("high")).toBe("fail");
    expect(severityToMeterTone("critical")).toBe("fail");

    expect(severityToGlyph("clean")).toBe("passed");
    expect(severityToGlyph("low")).toBe("waiting");
    expect(severityToGlyph("medium")).toBe("warning");
    expect(severityToGlyph("high")).toBe("failed");
    expect(severityToGlyph("critical")).toBe("failed");

    expect(severityBadgeClass("critical")).toContain("bg-fail-wash");
    expect(severityBadgeClass("critical")).not.toContain("text-white");
    expect(totalSeverityCount({ clean: 4, low: 2, medium: 1, high: 3, critical: 1 })).toBe(11);
  });

  test("previewPages keeps page previews and image sources, with their page numbers", () => {
    const mk = (id: string, kind: ArtifactRef["kind"], page?: number): ArtifactRef => ({
      artifact_id: id,
      module: "fraud",
      kind,
      storage_key: `fraud/frd-1/${id}.webp`,
      sha256: "abc",
      mime_type: "image/webp",
      byte_size: 1024,
      bucket: null,
      source_artifact_id: null,
      page: page ?? null,
    });

    const pages = previewPages([
      mk("p1", "page_preview", 1),
      mk("p3", "page_preview", 3),
      mk("r1", "json_report"),
      mk("s1", "source_document"),
    ]);
    expect(pages.map((i) => [i.artifact.artifact_id, i.page])).toEqual([
      ["p1", 1],
      ["p3", 3],
      ["s1", 3],
    ]);
  });

  test("validateExtractedJson and label formatters handle valid and invalid inputs", () => {
    expect(validateExtractedJson("")).toEqual({ valid: true, error: null });
    expect(validateExtractedJson('{"iban":"DE89"}')).toEqual({ valid: true, error: null });
    expect(validateExtractedJson("[1, 2]")).toEqual({ valid: false, error: "notObject" });
    expect(validateExtractedJson("{bad")).toEqual({ valid: false, error: "syntax" });

    expect(shortAnalysisId("frd-1234567890ab")).toBe("567890ab");
    expect(shortAnalysisId("frd-1")).toBe("frd-1");
    expect(formatSourceLabel(["a.pdf", "b.png"], "Fallback")).toBe("a.pdf, b.png");
    expect(formatSourceLabel([], "Fallback")).toBe("Fallback");
  });

  test("matchEvidencePage and findingMatchesPage disambiguate multi-document pages by source_artifact_id", () => {
    const mk = (
      id: string,
      kind: ArtifactRef["kind"],
      page: number,
      sourceId: string,
    ): ArtifactRef => ({
      artifact_id: id,
      module: "fraud",
      kind,
      storage_key: `fraud/frd-1/${id}.png`,
      sha256: "abc",
      mime_type: "image/png",
      byte_size: 512,
      bucket: null,
      page,
      source_artifact_id: sourceId,
    });
    const pages = previewPages([
      mk("p1", "page_preview", 1, "src-a"),
      mk("p2", "page_preview", 1, "src-b"),
    ]);
    const findingB: FraudFinding = {
      ...UNLOCATED,
      detector: "pdf_visual",
      code: "PDF_TEXT_COVERED",
      severity: "high",
      title: "Opaque shape covers earlier text",
      detail: "Detail",
      page: 1,
      source_artifact_id: "src-b",
      bbox: [0.1, 0.1, 0.4, 0.4],
      signal_class: "hard",
      signal_family: "pdf_visual",
      confidence: 0.92,
    };

    expect(matchEvidencePage(pages, findingB.page, findingB.source_artifact_id, false)).toBe(1);
    expect(findingMatchesPage(findingB, pages[0] ?? null, false)).toBe(false);
    expect(findingMatchesPage(findingB, pages[1] ?? null, false)).toBe(true);
  });
});
