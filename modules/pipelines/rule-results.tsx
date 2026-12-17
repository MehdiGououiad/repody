"use client";

import { ChevronDown } from "lucide-react";
import { skipToken, useQuery } from "@tanstack/react-query";
import { useTranslations } from "next-intl";
import { Button } from "@/components/ui/button";
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible";
import { StatusGlyph } from "@/components/ui/status-glyph";
import { isTransientApiError } from "@/lib/api/api-error";
import { downloadCaseArtifact } from "@/lib/api/generated/core/cases/cases";
import type { PipelineRunResponse } from "@/lib/api/generated/core/model";
import { cn } from "@/lib/utils";
import { parseRuleResults, ruleNames, ruleReportId, type RuleResult } from "./helpers";

function ruleGlyph({ status, action }: RuleResult) {
  if (status === "passed") return "passed" as const;
  return status === "failed" && action === "reject" ? ("failed" as const) : ("warning" as const);
}

/** What each rule of the run compared, the ones that did not pass first. */
export function RuleResults({
  caseId,
  run,
  corrected,
  reviewed,
  checking = false,
}: Readonly<{
  caseId: string;
  run: PipelineRunResponse;
  /** A reviewer changed values since: the rules saw the ones that were read. */
  corrected: boolean;
  /** The rules on the corrected values, when Core checked them again. */
  reviewed: RuleResult[] | null;
  /** Core is checking the last correction. */
  checking?: boolean;
}>) {
  const t = useTranslations("cases");
  const reportId = ruleReportId(run);
  const query = useQuery({
    queryKey: ["case-rule-report", caseId, reportId],
    queryFn:
      reportId && !reviewed
        ? async ({ signal }) =>
            parseRuleResults(await downloadCaseArtifact(caseId, reportId, { signal }))
        : skipToken,
    staleTime: Number.POSITIVE_INFINITY,
    retry: (failures, error) => failures < 2 && isTransientApiError(error),
  });
  if (query.isError && !reviewed) {
    return (
      <output className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-warn/40 bg-warn-wash px-3 py-2 text-xs text-warn-ink">
        {t("rulesLoadFailed")}
        <Button type="button" variant="secondary" size="xs" onClick={() => void query.refetch()}>
          {t("retry")}
        </Button>
      </output>
    );
  }
  const results = reviewed ?? query.data;
  if (!results?.length) return null;

  const names = ruleNames(run);
  const open = results.filter(({ status }) => status !== "passed");
  const passed = results.filter(({ status }) => status === "passed");
  const item = (result: RuleResult) => (
    <li key={result.ruleId} className="flex items-start gap-2 px-3.5 py-2 text-xs">
      <StatusGlyph status={ruleGlyph(result)} className="mt-0.5 size-3.5 shrink-0" />
      <div className="flex min-w-0 flex-col gap-0.5">
        <span className="font-medium text-ink">
          {names.get(result.ruleId) || result.expression}
        </span>
        {result.status === "passed" ? null : (
          <span className="break-words text-ink-2">
            {result.status === "failed" && result.left !== null && result.right !== null
              ? t("ruleCompared", { left: result.left, right: result.right })
              : t(`ruleStatus.${result.status}`)}
          </span>
        )}
      </div>
    </li>
  );

  return (
    <section
      aria-label={t("rulesTitle")}
      aria-busy={checking}
      className="shrink-0 overflow-hidden rounded-lg border border-line bg-panel shadow-panel"
    >
      <header className="flex flex-wrap items-center justify-between gap-2 border-b border-line px-3.5 py-2">
        <h3 className="text-[13px] font-semibold text-ink">{t("rulesTitle")}</h3>
        <span
          className={cn(
            "text-xs tabular-nums",
            open.length > 0 ? "text-warn-ink" : "text-pass-ink",
          )}
        >
          {open.length > 0
            ? t("rulesNotPassed", { count: open.length, total: results.length })
            : t("rulesAllPassed", { count: results.length })}
        </span>
      </header>
      {open.length > 0 ? <ul className="divide-y divide-line">{open.map(item)}</ul> : null}
      {passed.length > 0 ? (
        <Collapsible className={cn(open.length > 0 && "border-t border-line")}>
          <CollapsibleTrigger className="group w-full px-3.5 py-2 text-xs">
            <StatusGlyph status="passed" />
            {t("rulesPassed", { count: passed.length })}
            <ChevronDown
              className="transition-transform duration-150 group-data-open:rotate-180"
              aria-hidden
            />
          </CollapsibleTrigger>
          <CollapsibleContent>
            <ul className="divide-y divide-line border-t border-line">{passed.map(item)}</ul>
          </CollapsibleContent>
        </Collapsible>
      ) : null}
      {corrected ? (
        <p className="border-t border-line px-3.5 py-2 text-xs text-ink-3">
          {t(reviewed ? "rulesAfterCorrections" : "rulesBeforeCorrections")}
        </p>
      ) : null}
    </section>
  );
}
