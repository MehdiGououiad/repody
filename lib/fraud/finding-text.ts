import type { useTranslations } from "next-intl";
import type en from "@/messages/en.json";
import type { FraudAnalysisSummary, FraudFinding } from "@/lib/api/generated/core/model";

type FindingCode = keyof typeof en.fraud.findings;
type FraudTranslator = ReturnType<typeof useTranslations<"fraud">>;

const SEVERITY_RANK: Record<FraudAnalysisSummary["severity"], number> = {
  critical: 5,
  high: 4,
  medium: 3,
  low: 2,
  clean: 1,
};

export function sortFindingsBySeverity(findings: readonly FraudFinding[]): FraudFinding[] {
  return [...findings].sort((a, b) => SEVERITY_RANK[b.severity] - SEVERITY_RANK[a.severity]);
}

/** What the document shows, taken from the evidence: the words a person compares with the paper. */
export type FindingFact =
  | { key: "changed"; values: { before: string; after: string } }
  | { key: "added" | "removed" | "covered" | "notOnPage" | "address" | "program"; value: string };

function records(value: unknown): Record<string, unknown>[] {
  return Array.isArray(value)
    ? value.filter((item) => typeof item === "object" && item !== null && !Array.isArray(item))
    : [];
}

function text(value: unknown): string {
  return typeof value === "string" ? value.trim() : "";
}

export function findingFact(finding: FraudFinding): FindingFact | null {
  const evidence = finding.evidence_data ?? {};

  // The same change the finding's page and box point to: an amount first, as the engine picks it.
  const changes = records(evidence.text_diffs);
  const change = changes.find((item) => item.amount_or_id === true) ?? changes[0];
  if (change) {
    const before = text(change.before);
    const after = text(change.after);
    if (before && after) return { key: "changed", values: { before, after } };
    if (after) return { key: "added", value: after };
    if (before) return { key: "removed", value: before };
  }

  const covered = text(records(evidence.examples)[0]?.covered_text);
  if (covered) return { key: "covered", value: covered };

  const missing = text(records(evidence.mismatches)[0]?.xml_value) || text(evidence.barcode_value);
  if (missing) return { key: "notOnPage", value: missing };

  const host = text(evidence.host);
  if (host) return { key: "address", value: host };

  const programs = Array.isArray(evidence.matched_tools)
    ? evidence.matched_tools.map(text).filter(Boolean).join(", ")
    : "";
  return programs ? { key: "program", value: programs } : null;
}

/**
 * A finding in the reader's language. The engine's own words are English and written for an
 * expert: they are the fallback for a code this version of the app does not know yet.
 */
export function findingText(
  t: FraudTranslator,
  finding: FraudFinding,
): { title: string; meaning: string; fact: string | null } {
  const code = finding.code as FindingCode;
  if (!t.has(`findings.${code}.title`)) {
    return { title: finding.title, meaning: finding.detail, fact: null };
  }
  const fact = findingFact(finding);
  return {
    title: t(`findings.${code}.title`),
    meaning: t(`findings.${code}.meaning`),
    fact: !fact
      ? null
      : fact.key === "changed"
        ? t("fact.changed", fact.values)
        : t(`fact.${fact.key}`, { value: fact.value }),
  };
}
