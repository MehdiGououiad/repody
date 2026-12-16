"use client";

import { useQuery } from "@tanstack/react-query";
import { useFormatter, useTranslations } from "next-intl";
import { AppLink } from "@/components/ui/app-link";
import {
  getListSimilarCasesQueryKey,
  getListSimilarCasesQueryOptions,
} from "@/lib/api/generated/core/cases/cases";
import type { CaseRecord } from "./types";

/** The other cases that hold the same document, such as an invoice sent twice. */
export function SimilarCases({ caseRecord }: Readonly<{ caseRecord: CaseRecord }>) {
  const t = useTranslations("cases");
  const format = useFormatter();
  const { data } = useQuery({
    ...getListSimilarCasesQueryOptions(caseRecord.id),
    // The values it is compared by change when the case does.
    queryKey: [...getListSimilarCasesQueryKey(caseRecord.id), caseRecord.updated_at],
  });
  if (!data?.length) return null;

  return (
    <section
      aria-label={t("similarTitle")}
      className="flex flex-col gap-1 rounded-lg border border-warn/40 bg-warn-wash px-3 py-2 text-xs text-warn-ink"
    >
      <p className="font-medium">{t("similarTitle")}</p>
      <ul className="flex flex-col gap-1">
        {data.map((other) => (
          <li key={other.id}>
            <AppLink href={`/cases/${encodeURIComponent(other.id)}`} className="underline">
              {other.external_ref || other.id}
            </AppLink>{" "}
            {t(other.same_file ? "similarFile" : "similarValues", {
              date: format.dateTime(new Date(other.created_at), { dateStyle: "medium" }),
            })}
          </li>
        ))}
      </ul>
    </section>
  );
}
