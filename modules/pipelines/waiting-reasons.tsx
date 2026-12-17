"use client";

import { ArrowRight } from "lucide-react";
import Link from "next/link";
import { useTranslations } from "next-intl";
import { useGetFraudAnalysis } from "@/lib/api/generated/core/fraud/fraud";
import type { ReviewReason } from "@/lib/api/generated/core/model";
import { findingText, sortFindingsBySeverity } from "@/lib/fraud/finding-text";

/** What the authenticity check found. Its minor remarks show only when there is nothing else. */
function AuthenticityFindings({ analysisId }: { analysisId: string }) {
  const t = useTranslations("fraud");
  const tCases = useTranslations("cases");
  const { data } = useGetFraudAnalysis(analysisId);
  const all = sortFindingsBySeverity(data?.findings ?? []);
  const serious = all.filter(({ severity }) => severity !== "low");
  const findings = serious.length > 0 ? serious : all;
  return (
    <>
      {findings.length > 0 ? (
        <ul className="flex flex-col gap-1.5">
          {findings.map((finding) => {
            const { title, fact } = findingText(t, finding);
            return (
              <li key={`${finding.code}-${finding.page ?? 0}-${finding.detail}`}>
                <p className="text-ink">{title}</p>
                {fact ? <p className="font-medium break-words text-ink">{fact}</p> : null}
              </li>
            );
          })}
        </ul>
      ) : null}
      <Link
        href={`/fraud/${encodeURIComponent(analysisId)}`}
        className="inline-flex w-fit items-center gap-1 font-medium text-accent-ink underline-offset-2 hover:underline"
      >
        {tCases("seeOnDocument")}
        <ArrowRight className="size-3.5" aria-hidden />
      </Link>
    </>
  );
}

/** Why this case needs a person: the first thing whoever opens it has to know. */
export function WaitingReasons({
  reasons,
  fraudAnalysisId,
}: {
  reasons: readonly ReviewReason[];
  fraudAnalysisId: string | null;
}) {
  const t = useTranslations("cases");
  if (reasons.length === 0) return null;
  return (
    <section className="flex flex-col gap-2 rounded-lg border border-warn/40 bg-warn-wash/50 px-3.5 py-3 text-[13px]">
      <h3 className="font-semibold text-ink">{t("waitingForTitle")}</h3>
      <ul className="flex list-disc flex-col gap-1 ps-4 text-ink">
        {reasons.map(({ kind, count }) => (
          <li key={kind}>{t(`waitingFor.${kind}`, { count: count ?? 1 })}</li>
        ))}
      </ul>
      {fraudAnalysisId && reasons.some(({ kind }) => kind === "authenticity") ? (
        <AuthenticityFindings analysisId={fraudAnalysisId} />
      ) : null}
    </section>
  );
}
