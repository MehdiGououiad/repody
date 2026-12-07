import type { ArtifactRef, FraudAnalysisSummary, FraudFinding, FraudSeverity } from "./types";

export const FRAUD_SEVERITIES: readonly FraudSeverity[] = [
  "critical",
  "high",
  "medium",
  "low",
  "clean",
];

const SEVERITY_RANK: Record<FraudSeverity, number> = {
  critical: 5,
  high: 4,
  medium: 3,
  low: 2,
  clean: 1,
};

export function sortFindingsBySeverity(findings: readonly FraudFinding[]): FraudFinding[] {
  return [...findings].sort((a, b) => SEVERITY_RANK[b.severity] - SEVERITY_RANK[a.severity]);
}

export function groupFindingsByTier(
  findings: readonly FraudFinding[],
): Record<1 | 2 | 3, FraudFinding[]> {
  const grouped: Record<1 | 2 | 3, FraudFinding[]> = { 1: [], 2: [], 3: [] };
  for (const item of sortFindingsBySeverity(findings)) {
    grouped[item.tier].push(item);
  }
  return grouped;
}

export function normalizeBboxToPercent(bbox: readonly [number, number, number, number]): {
  left: string;
  top: string;
  width: string;
  height: string;
} {
  const [x1, y1, x2, y2] = bbox;
  const clampedX1 = Math.max(0, Math.min(1, x1));
  const clampedY1 = Math.max(0, Math.min(1, y1));
  const clampedX2 = Math.max(clampedX1, Math.min(1, x2));
  const clampedY2 = Math.max(clampedY1, Math.min(1, y2));
  return {
    left: `${(clampedX1 * 100).toFixed(2)}%`,
    top: `${(clampedY1 * 100).toFixed(2)}%`,
    width: `${Math.max(1, (clampedX2 - clampedX1) * 100).toFixed(2)}%`,
    height: `${Math.max(1, (clampedY2 - clampedY1) * 100).toFixed(2)}%`,
  };
}

export function artifactImageUrl(analysisId: string, artifactId: string): string {
  return `/api/core/v1/fraud/analyses/${encodeURIComponent(analysisId)}/artifacts/${encodeURIComponent(artifactId)}`;
}

export function severityToGlyph(
  severity: FraudSeverity,
): "passed" | "warning" | "failed" | "waiting" {
  switch (severity) {
    case "clean":
      return "passed";
    case "low":
      return "waiting";
    case "medium":
      return "warning";
    case "high":
    case "critical":
      return "failed";
  }
}

export function severityToMeterTone(severity: FraudSeverity): "neutral" | "pass" | "warn" | "fail" {
  switch (severity) {
    case "clean":
      return "pass";
    case "low":
      return "neutral";
    case "medium":
      return "warn";
    case "high":
    case "critical":
      return "fail";
  }
}

export function severityBadgeClass(severity: FraudSeverity): string {
  switch (severity) {
    case "clean":
      return "bg-pass-wash text-pass-ink border-pass/30";
    case "low":
      return "bg-selected text-ink-2 border-line-strong";
    case "medium":
      return "bg-warn-wash text-warn-ink border-warn/35";
    case "high":
      return "bg-fail-wash text-fail-ink border-fail/35";
    case "critical":
      return "bg-fail-wash text-fail-ink border-fail/50 font-semibold";
  }
}

export function totalSeverityCount(counts: Record<string, number>): number {
  return (
    (counts.clean ?? 0) +
    (counts.low ?? 0) +
    (counts.medium ?? 0) +
    (counts.high ?? 0) +
    (counts.critical ?? 0)
  );
}

export function filterAnalyses(
  items: readonly FraudAnalysisSummary[],
  filters: {
    severity?: FraudSeverity | null;
    fourEyesOnly?: boolean;
    q?: string | null;
  },
): FraudAnalysisSummary[] {
  const needle = filters.q?.trim().toLowerCase() ?? "";
  return items.filter((item) => {
    if (filters.severity && item.severity !== filters.severity) return false;
    if (filters.fourEyesOnly && !item.requires_four_eyes) return false;
    if (needle) {
      const haystacks = [item.id, item.case_id ?? "", ...(item.source_filenames ?? [])];
      const matched = haystacks.some((value) => value.toLowerCase().includes(needle));
      if (!matched) return false;
    }
    return true;
  });
}

export type ArtifactPageItem = {
  artifact: ArtifactRef;
  page: number;
};

export function artifactPageNumber(artifact: ArtifactRef, fallbackIndex: number): number {
  if (artifact.page != null && artifact.page >= 1) return artifact.page;
  const name = artifact.storage_key.split("/").at(-1) ?? "";
  const match = /(?:page[_-]?|p[_-]?)(\d+)/i.exec(name);
  if (match?.[1]) {
    const parsed = Number.parseInt(match[1], 10);
    if (Number.isFinite(parsed) && parsed >= 1) return parsed;
  }
  return fallbackIndex + 1;
}

export function groupArtifactsByKind(artifacts: readonly ArtifactRef[]): {
  sources: ArtifactPageItem[];
  heatmaps: ArtifactPageItem[];
  diffs: ArtifactPageItem[];
} {
  const sources: ArtifactPageItem[] = [];
  const heatmaps: ArtifactPageItem[] = [];
  const diffs: ArtifactPageItem[] = [];

  for (const artifact of artifacts) {
    if (
      artifact.kind === "page_preview" ||
      (artifact.kind === "source_document" && artifact.mime_type.startsWith("image/"))
    ) {
      sources.push({ artifact, page: artifactPageNumber(artifact, sources.length) });
    } else if (artifact.kind === "forensic_heatmap") {
      heatmaps.push({ artifact, page: artifactPageNumber(artifact, heatmaps.length) });
    } else if (artifact.kind === "pdf_revision_diff") {
      diffs.push({ artifact, page: artifactPageNumber(artifact, diffs.length) });
    }
  }

  return { sources, heatmaps, diffs };
}

export function matchEvidencePage(
  items: readonly ArtifactPageItem[],
  page: number | null | undefined,
  sourceId: string | null | undefined,
  legacySingleSource: boolean,
): number {
  if (page == null) return -1;
  if (sourceId) {
    return items.findIndex(
      (item) => item.page === page && item.artifact.source_artifact_id === sourceId,
    );
  }
  if (!legacySingleSource) return -1;
  const matches = (item: ArtifactPageItem) =>
    item.page === page && !item.artifact.source_artifact_id;
  const first = items.findIndex(matches);
  return first === items.findLastIndex(matches) ? first : -1;
}

type EvidenceTab = "heatmap" | "diff" | "original";

export function locateFindingEvidence(
  finding: FraudFinding,
  pages: Record<EvidenceTab, ArtifactPageItem[]>,
  legacySingleSource: boolean,
): { tab: EvidenceTab; index: number } | null {
  const tabs = ["diff", "heatmap", "original"] as const;
  for (const tab of tabs) {
    const index = pages[tab].findIndex(
      (item) => item.artifact.artifact_id === finding.evidence_artifact_id,
    );
    if (index >= 0) return { tab, index };
  }

  const preferred =
    finding.code === "PDF_REVISION_VISUAL_CHANGE"
      ? tabs
      : (["heatmap", "original", "diff"] as const);
  for (const tab of preferred) {
    const index = matchEvidencePage(
      pages[tab],
      finding.page,
      finding.source_artifact_id,
      legacySingleSource,
    );
    if (index >= 0) return { tab, index };
  }
  return null;
}

export function findingMatchesPage(
  finding: FraudFinding,
  active: ArtifactPageItem | null,
  legacySingleSource: boolean,
): boolean {
  if (!active || !finding.bbox) return false;
  if (finding.evidence_artifact_id === active.artifact.artifact_id) return true;
  return (
    matchEvidencePage([active], finding.page, finding.source_artifact_id, legacySingleSource) === 0
  );
}

export function validateExtractedJson(raw: string): {
  valid: boolean;
  error: "syntax" | "notObject" | null;
} {
  const trimmed = raw.trim();
  if (!trimmed) return { valid: true, error: null };
  try {
    const parsed: unknown = JSON.parse(trimmed);
    if (typeof parsed !== "object" || parsed === null || Array.isArray(parsed)) {
      return { valid: false, error: "notObject" };
    }
    return { valid: true, error: null };
  } catch {
    return { valid: false, error: "syntax" };
  }
}

export function shortAnalysisId(id: string): string {
  return id.length > 10 ? id.slice(-8) : id;
}

export function formatSourceLabel(
  filenames: readonly string[] | undefined,
  fallback: string,
): string {
  if (!filenames || filenames.length === 0) return fallback;
  return filenames.join(", ");
}
