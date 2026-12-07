"use client";

import { AlertTriangle, ArrowUpRight, Eye, Layers, Scan } from "lucide-react";
import Link from "next/link";
import { useTranslations } from "next-intl";
import {
  Accordion,
  AccordionContent,
  AccordionItem,
  AccordionTrigger,
} from "@/components/ui/accordion";
import { Button } from "@/components/ui/button";
import { Meter } from "@/components/ui/meter";
import { StatusGlyph } from "@/components/ui/status-glyph";
import { cn } from "@/lib/utils";
import { useShowModuleSwitcher } from "@/modules/core/entitlement-context";
import {
  groupFindingsByTier,
  severityBadgeClass,
  severityToGlyph,
  severityToMeterTone,
} from "./helpers";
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
  const showModuleSwitcher = useShowModuleSwitcher();
  const findings = analysis.findings ?? [];
  const grouped = groupFindingsByTier(findings);
  const activeTiers = ([1, 2, 3] as const).filter((tier) => grouped[tier].length > 0);
  const defaultOpenTiers = activeTiers.map((tier) => String(tier));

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
          {analysis.short_circuit_recommended ? (
            <span className="inline-flex h-6 items-center gap-1.5 rounded-md bg-fail-wash px-2 text-xs font-medium text-fail-ink">
              <AlertTriangle className="size-3.5 shrink-0" aria-hidden />
              {t("shortCircuitRecommended")}
            </span>
          ) : null}
          {analysis.requires_four_eyes ? (
            <span className="inline-flex h-6 items-center gap-1.5 rounded-md bg-warn-wash px-2 text-xs font-medium text-warn-ink">
              <Eye className="size-3.5 shrink-0" aria-hidden />
              {t("fourEyesRequired")}
            </span>
          ) : null}
        </div>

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
        <section className="rounded-xl bg-raised px-4 shadow-panel">
          <Accordion multiple defaultValue={defaultOpenTiers}>
            {activeTiers.map((tier) => {
              const items = grouped[tier];
              const topSeverity = items[0]?.severity ?? "low";
              return (
                <AccordionItem key={tier} value={String(tier)}>
                  <AccordionTrigger>
                    <span className="flex items-center gap-2">
                      <StatusGlyph status={severityToGlyph(topSeverity)} />
                      <span className="eyebrow text-ink">{t(`tier.${tier}`)}</span>
                      <span className="ms-auto rounded-full bg-selected px-2 py-0.5 font-mono text-2xs tabular-nums text-ink-3">
                        {items.length}
                      </span>
                    </span>
                  </AccordionTrigger>
                  <AccordionContent>
                    <div className="flex flex-col gap-2">
                      {items.map((item) => {
                        const isSelected = selectedFinding === item;
                        return (
                          <button
                            key={`${item.code}-${item.page ?? 0}-${item.detail}`}
                            type="button"
                            aria-pressed={isSelected}
                            onClick={() => onSelectFinding(item)}
                            className={cn(
                              "flex w-full cursor-pointer flex-col gap-1.5 rounded-lg border p-3 text-start outline-none transition-colors focus-visible:shadow-[0_0_0_2px_var(--focus)]",
                              isSelected
                                ? "border-accent bg-selected"
                                : "border-line bg-panel hover:bg-hover",
                            )}
                          >
                            <div className="flex items-start justify-between gap-2">
                              <span className="flex min-w-0 items-center gap-1.5 text-[13px] font-semibold text-ink">
                                <StatusGlyph status={severityToGlyph(item.severity)} />
                                <span className="truncate">{item.title}</span>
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
                            <p className="text-xs leading-relaxed text-ink-2">{item.detail}</p>
                            <div className="flex flex-wrap items-center gap-x-2.5 gap-y-1 pt-0.5 font-mono text-2xs text-ink-3">
                              <span>{item.code}</span>
                              <span>· {item.detector}</span>
                              {item.page != null ? <span>· p.{item.page}</span> : null}
                              {item.bbox ? (
                                <span className="inline-flex items-center gap-1 text-accent-ink">
                                  <Scan className="size-3" aria-hidden />
                                  {t("hasBbox")}
                                </span>
                              ) : null}
                              {item.evidence_artifact_id ? (
                                <span className="inline-flex items-center gap-1 text-ink-2">
                                  <Layers className="size-3" aria-hidden />
                                  {t("hasEvidence")}
                                </span>
                              ) : null}
                            </div>
                          </button>
                        );
                      })}
                    </div>
                  </AccordionContent>
                </AccordionItem>
              );
            })}
          </Accordion>
        </section>
      )}
    </div>
  );
}
