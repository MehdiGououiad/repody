import { describe, expect, test } from "bun:test";
import {
  artifactImageUrl,
  artifactPageNumber,
  filterAnalyses,
  findingMatchesPage,
  formatSourceLabel,
  FRAUD_SEVERITIES,
  groupArtifactsByKind,
  groupFindingsByTier,
  locateFindingEvidence,
  normalizeBboxToPercent,
  severityBadgeClass,
  severityToGlyph,
  severityToMeterTone,
  shortAnalysisId,
  sortFindingsBySeverity,
  totalSeverityCount,
  validateExtractedJson,
} from "./helpers";
import type { ArtifactRef, FraudAnalysisSummary, FraudFinding } from "./types";

describe("fraud helpers", () => {
  test("sortFindingsBySeverity and groupFindingsByTier order findings cleanly", () => {
    const sample: FraudFinding[] = [
      {
        detector: "pdf_structure",
        tier: 1,
        code: "LOW_1",
        severity: "low",
        title: "Low",
        detail: "Detail",
        signal_class: "contextual",
        signal_family: "pdf_structure",
        confidence: 0.7,
      },
      {
        detector: "pdf_revision_diff",
        tier: 1,
        code: "CRIT_1",
        severity: "critical",
        title: "Crit",
        detail: "Detail",
        signal_class: "hard",
        signal_family: "revision",
        confidence: 0.99,
      },
      {
        detector: "visual_classical",
        tier: 3,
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

    const grouped = groupFindingsByTier(sample);
    expect(grouped[1].map((f) => f.code)).toEqual(["CRIT_1", "LOW_1"]);
    expect(grouped[2]).toEqual([]);
    expect(grouped[3].map((f) => f.code)).toEqual(["HIGH_3"]);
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
  });

  test("filterAnalyses filters by severity, four-eyes flag, and search query", () => {
    const rows: FraudAnalysisSummary[] = [
      {
        id: "frd-000001",
        case_id: "case-alpha",
        pipeline_id: "pipe-1",
        mode: "standalone",
        document_type: "generic",
        created_at: "2026-11-27T10:00:00Z",
        source_filenames: ["wire_transfer.pdf"],
        risk_score: 88,
        severity: "critical",
        findings_count: 3,
        short_circuit_recommended: true,
        requires_four_eyes: true,
        artifact_count: 2,
      },
      {
        id: "frd-000002",
        case_id: "case-beta",
        pipeline_id: "pipe-2",
        mode: "pre_check",
        document_type: "payslip",
        created_at: "2026-11-27T09:00:00Z",
        source_filenames: ["payslip.png"],
        risk_score: 8,
        severity: "clean",
        findings_count: 0,
        short_circuit_recommended: false,
        requires_four_eyes: false,
        artifact_count: 1,
      },
    ];

    expect(filterAnalyses(rows, { severity: "critical" }).map((r) => r.id)).toEqual(["frd-000001"]);
    expect(filterAnalyses(rows, { fourEyesOnly: true }).map((r) => r.id)).toEqual(["frd-000001"]);
    expect(filterAnalyses(rows, { q: "payslip" }).map((r) => r.id)).toEqual(["frd-000002"]);
    expect(filterAnalyses(rows, { q: "CASE-ALPHA" }).map((r) => r.id)).toEqual(["frd-000001"]);
    expect(totalSeverityCount({ clean: 4, low: 2, medium: 1, high: 3, critical: 1 })).toBe(11);
  });

  test("groupArtifactsByKind separates sources, heatmaps, and revision diffs with page numbers", () => {
    const mk = (id: string, kind: ArtifactRef["kind"], key: string): ArtifactRef => ({
      artifact_id: id,
      module: "fraud",
      kind,
      storage_key: key,
      sha256: "abc",
      mime_type: "image/png",
      byte_size: 1024,
    });

    const grouped = groupArtifactsByKind([
      mk("s1", "source_document", "fraud/frd-1/page_1.png"),
      mk("h1", "forensic_heatmap", "fraud/frd-1/heatmap_page_1.png"),
      mk("h2", "forensic_heatmap", "fraud/frd-1/heatmap_page_3.png"),
      mk("d1", "pdf_revision_diff", "fraud/frd-1/revision_diff.png"),
    ]);

    expect(grouped.sources.map((i) => [i.artifact.artifact_id, i.page])).toEqual([["s1", 1]]);
    expect(grouped.heatmaps.map((i) => [i.artifact.artifact_id, i.page])).toEqual([
      ["h1", 1],
      ["h2", 3],
    ]);
    expect(grouped.diffs.map((i) => [i.artifact.artifact_id, i.page])).toEqual([["d1", 1]]);
    expect(artifactPageNumber(mk("x", "forensic_heatmap", "no_num.png"), 4)).toBe(5);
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

  test("locateFindingEvidence and findingMatchesPage disambiguate multi-document pages by source_artifact_id", () => {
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
      page,
      source_artifact_id: sourceId,
    });
    const pages = groupArtifactsByKind([
      mk("p1", "page_preview", 1, "src-a"),
      mk("p2", "page_preview", 1, "src-b"),
      mk("h1", "forensic_heatmap", 1, "src-a"),
      mk("h2", "forensic_heatmap", 1, "src-b"),
    ]);
    const findingB: FraudFinding = {
      detector: "visual_classical",
      tier: 3,
      code: "ELA_ANOMALY",
      severity: "high",
      title: "Localized anomaly",
      detail: "Detail",
      page: 1,
      source_artifact_id: "src-b",
      bbox: [0.1, 0.1, 0.4, 0.4],
      signal_class: "corroborating",
      signal_family: "ela",
      confidence: 0.85,
    };

    expect(
      locateFindingEvidence(
        findingB,
        { heatmap: pages.heatmaps, diff: pages.diffs, original: pages.sources },
        false,
      ),
    ).toEqual({ tab: "heatmap", index: 1 });
    expect(findingMatchesPage(findingB, pages.heatmaps[0] ?? null, false)).toBe(false);
    expect(findingMatchesPage(findingB, pages.heatmaps[1] ?? null, false)).toBe(true);
  });
});
