import { useTranslations } from "next-intl";

import { AppLink } from "@/components/ui/app-link";

import type { SplitCase } from "./helpers";

/** The cases started for the invoices of a file that held several. */
export function SplitCases({ cases, whole }: Readonly<{ cases: SplitCase[]; whole: boolean }>) {
  const t = useTranslations("cases");
  if (cases.length === 0) return null;
  const title = whole ? t("splitTitle", { count: cases.length }) : t("splitPartly");

  return (
    <section
      aria-label={title}
      className="flex flex-col gap-1 rounded-lg border border-line bg-panel px-3 py-2 text-xs text-ink-2"
    >
      <p className="font-medium text-ink">{title}</p>
      <ul className="flex flex-col gap-1">
        {cases.map(({ caseId, name, first, last }) => (
          <li key={caseId}>
            <AppLink href={`/cases/${encodeURIComponent(caseId)}`} className="underline">
              {name}
            </AppLink>{" "}
            {first === last ? t("splitPage", { page: first }) : t("splitPages", { first, last })}
          </li>
        ))}
      </ul>
    </section>
  );
}
