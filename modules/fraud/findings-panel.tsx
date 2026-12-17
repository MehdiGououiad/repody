"use client";

import { ArrowUpRight, ChevronDown, Clock, Eye, Repeat, Scan } from "lucide-react";
import Link from "next/link";
import { useFormatter, useTranslations } from "next-intl";
import { Button } from "@/components/ui/button";
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible";
import { Meter } from "@/components/ui/meter";
import { StatusGlyph } from "@/components/ui/status-glyph";
import { findingText, sortFindingsBySeverity } from "@/lib/fraud/finding-text";
import { cn } from "@/lib/utils";
import { useShowModuleSwitcher } from "@/modules/core/entitlement-context";
import { severityBadgeClass, severityToGlyph, severityToMeterTone } from "./helpers";
import type { FraudAnalysis, FraudFinding } from "./types";

export function FindingsPanel({
  analysis,
  selectedFinding,
  onSelectFinding,
}: {
  analysis: FraudAnalysis;
  selectedFinding: FraudFinding | null;
  onSelectFinding: (finding: FraudFinding) => void;
}) {
  const t = useTranslations("fraud");
  const format = useFormatter();
  const showModuleSwitcher = useShowModuleSwitcher();
  const findings = analysis.findings ?? [];
  const sorted = sortFindingsBySeverity(findings);
  const inspectedAt = analysis.inspected_at ?? analysis.created_at;

  return (
    <div className="flex flex-col gap-5 p-4 md:p-5">
      <section className="flex flex-col gap-3.5 rounded-xl bg-raised p-4 shadow-panel">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div>
            <p className="eyebrow text-ink-2">{t("riskScore")}</p>
            <p className="mt-1 text-[22px] font-semibold tracking-[-0.02em] tabular-nums text-ink">
              {analysis.risk_score}
              <span className="text-xs font-normal text-ink-3"> / 100</span>
            </p>
          </div>
          <span
            className={cn(
              "inline-flex items-center gap-1.5 rounded-full border px-2.5 py-1 text-xs font-medium",
              severityBadgeClass(analysis.severity),
            )}
          >
            <StatusGlyph status={severityToGlyph(analysis.severity)} />
            {t(`severity.${analysis.severity}`)}
          </span>
        </div>

        <Meter
          value={analysis.risk_score}
          min={0}
          max={100}
          tone={severityToMeterTone(analysis.severity)}
          aria-label={t("riskScore")}
          size="md"
        />

        <div className="flex flex-wrap items-center gap-2">
          <span className="inline-flex h-6 items-center rounded-md bg-selected px-2 text-xs font-medium text-ink-2">
            {t(`mode.${analysis.mode}`)}
          </span>
          {analysis.reused_inspection ? (
            <span className="inline-flex h-6 items-center gap-1.5 rounded-md bg-warn-wash px-2 text-xs font-medium text-warn-ink">
              <Repeat className="size-3.5 shrink-0" aria-hidden />
              {t("reusedInspectionBadge")}
            </span>
          ) : null}
          {analysis.requires_four_eyes ? (
            <span className="inline-flex h-6 items-center gap-1.5 rounded-md bg-warn-wash px-2 text-xs font-medium text-warn-ink">
              <Eye className="size-3.5 shrink-0" aria-hidden />
              {t("fourEyesRequired")}
            </span>
          ) : null}
          <span className="inline-flex h-6 items-center gap-1.5 rounded-md border border-line bg-panel px-2 text-xs tabular-nums text-ink-3">
            <Clock className="size-3 shrink-0" aria-hidden />
            <time dateTime={inspectedAt}>
              {t("inspectedAt", {
                time: format.dateTime(new Date(inspectedAt), {
                  dateStyle: "short",
                  timeStyle: "short",
                }),
              })}
            </time>
          </span>
        </div>

        {analysis.reused_inspection ? (
          <p className="rounded-lg border border-warn/40 bg-warn-wash/60 p-3 text-xs leading-relaxed text-warn-ink">
            {t("reusedInspectionNotice")}
          </p>
        ) : null}

        {analysis.explanation ? (
          <p className="rounded-lg border border-line bg-panel p-3 text-[13px] leading-relaxed text-ink-2">
            {analysis.explanation}
          </p>
        ) : null}

        {showModuleSwitcher ? (
          <div className="flex flex-wrap items-center gap-2 border-t border-line pt-3">
            <Button
              variant="secondary"
              size="sm"
              render={
                <Link href={`/cases?new=1&fraudAnalysisId=${encodeURIComponent(analysis.id)}`} />
              }
            >
              <span>{t("escalateToCases")}</span>
              <ArrowUpRight aria-hidden />
            </Button>
            {analysis.case_id ? (
              <Button
                variant="ghost"
                size="sm"
                render={<Link href={`/cases/${encodeURIComponent(analysis.case_id)}`} />}
              >
                <span>{t("viewLinkedCase")}</span>
                <ArrowUpRight aria-hidden />
              </Button>
            ) : null}
          </div>
        ) : null}
      </section>

      {findings.length === 0 ? (
        <div className="flex items-center gap-2.5 rounded-xl bg-raised p-4 text-[13px] text-ink-2 shadow-panel">
          <StatusGlyph status="passed" />
          <span>{t("noFindings")}</span>
        </div>
      ) : (
        <section className="flex flex-col gap-2 rounded-xl bg-raised p-4 shadow-panel">
          {sorted.map((item) => {
            const isSelected = selectedFinding === item;
            const { title, meaning, fact } = findingText(t, item);
            return (
              <div
                key={`${item.code}-${item.page ?? 0}-${item.detail}`}
                className={cn(
                  "rounded-lg border transition-colors",
                  isSelected ? "border-accent bg-selected" : "border-line bg-panel",
                )}
              >
                <button
                  type="button"
                  aria-pressed={isSelected}
                  onClick={() => onSelectFinding(item)}
                  className={cn(
                    "flex w-full cursor-pointer flex-col gap-1.5 rounded-lg p-3 pb-2 text-start outline-none transition-colors focus-visible:shadow-[0_0_0_2px_var(--focus)]",
                    !isSelected && "hover:bg-hover",
                  )}
                >
                  <div className="flex items-start justify-between gap-2">
                    <span className="flex min-w-0 items-center gap-1.5 text-[13px] font-semibold text-ink">
                      <StatusGlyph status={severityToGlyph(item.severity)} />
                      <span>{title}</span>
                    </span>
                    <span
                      className={cn(
                        "shrink-0 rounded-full border px-2 py-0.5 text-2xs font-medium",
                        severityBadgeClass(item.severity),
                      )}
                    >
                      {t(`severity.${item.severity}`)}
                    </span>
                  </div>
                  {fact ? (
                    <p className="text-[13px] font-medium break-words text-ink">{fact}</p>
                  ) : null}
                  <p className="text-[13px] leading-relaxed text-ink-2">{meaning}</p>
                  {item.page != null ? (
                    <p className="flex flex-wrap items-center gap-x-2.5 gap-y-1 text-xs text-ink-2">
                      <span>{t("artifactPage", { page: item.page })}</span>
                      {item.bbox ? (
                        <span className="inline-flex items-center gap-1 text-accent-ink">
                          <Scan className="size-3" aria-hidden />
                          {t("hasBbox")}
                        </span>
                      ) : null}
                    </p>
                  ) : null}
                </button>
                <Collapsible className="px-3 pb-2.5">
                  <CollapsibleTrigger className="group text-xs">
                    {t("technicalDetails")}
                    <ChevronDown
                      className="transition-transform group-data-open:rotate-180"
                      aria-hidden
                    />
                  </CollapsibleTrigger>
                  <CollapsibleContent>
                    <p className="pt-1.5 text-xs leading-relaxed break-words text-ink-2" lang="en">
                      {item.detail}
                    </p>
                    <p className="pt-1 font-mono text-2xs text-ink-3">{item.code}</p>
                  </CollapsibleContent>
                </Collapsible>
              </div>
            );
          })}
        </section>
      )}
    </div>
  );
}
