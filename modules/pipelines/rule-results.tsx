"use client";

import { skipToken, useQuery } from "@tanstack/react-query";
import { useTranslations } from "next-intl";
import { Button } from "@/components/ui/button";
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
}: Readonly<{
  caseId: string;
  run: PipelineRunResponse;
  /** A reviewer changed values since: the rules saw the ones that were read. */
  corrected: boolean;
  /** The rules on the values the Maker submitted, when Core checked them again. */
  reviewed: RuleResult[] | null;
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
  const ordered = [
    ...results.filter(({ status }) => status !== "passed"),
    ...results.filter(({ status }) => status === "passed"),
  ];
  const open = results.filter(({ status }) => status !== "passed").length;

  return (
    <section
      aria-label={t("rulesTitle")}
      className="shrink-0 overflow-hidden rounded-lg border border-line bg-panel shadow-panel"
    >
      <header className="flex flex-wrap items-center justify-between gap-2 border-b border-line px-3.5 py-2">
        <h3 className="text-[13px] font-semibold text-ink">{t("rulesTitle")}</h3>
        <span className={cn("text-xs tabular-nums", open > 0 ? "text-warn-ink" : "text-pass-ink")}>
          {open > 0
            ? t("rulesNotPassed", { count: open, total: results.length })
            : t("rulesAllPassed", { count: results.length })}
        </span>
      </header>
      <ul className="divide-y divide-line">
        {ordered.map((result) => (
          <li key={result.ruleId} className="flex items-start gap-2 px-3.5 py-2 text-xs">
            <StatusGlyph status={ruleGlyph(result)} className="mt-0.5 size-3.5 shrink-0" />
            <div className="flex min-w-0 flex-col gap-0.5">
              <span className="font-medium text-ink">
                {names.get(result.ruleId) || result.expression}
              </span>
              {result.status === "passed" ? null : (
                <>
                  {names.get(result.ruleId) ? (
                    <span className="break-words font-mono text-ink-3">{result.expression}</span>
                  ) : null}
                  <span className="break-words text-ink-2">
                    {result.status === "failed" && result.left !== null && result.right !== null
                      ? t("ruleCompared", { left: result.left, right: result.right })
                      : t(`ruleStatus.${result.status}`)}
                  </span>
                </>
              )}
            </div>
          </li>
        ))}
      </ul>
      {corrected ? (
        <p className="border-t border-line px-3.5 py-2 text-xs text-ink-3">
          {t(reviewed ? "rulesAfterCorrections" : "rulesBeforeCorrections")}
        </p>
      ) : null}
    </section>
  );
}
