"use client";

import { useTranslations } from "next-intl";
import { StatusGlyph } from "@/components/ui/status-glyph";
import type { DocumentDef, RuleCheck, WorkflowRule } from "@/lib/types";
import { RuleMenu } from "./rule-menu";

/** A rule made outside the builder: shown as it reads, and kept as it is. */
export function AdvancedRuleCard({
  rule,
  documents,
  validation,
  onRemove,
}: {
  rule: WorkflowRule;
  documents: DocumentDef[];
  validation?: RuleCheck;
  onRemove: () => void;
}) {
  const t = useTranslations("workflows.builder.rules");
  const issues = validation?.issues ?? [];
  const names = documents
    .filter((doc) => rule.appliesTo.includes(doc.id))
    .map((doc) => doc.documentType);
  return (
    <section className="overflow-hidden rounded-xl bg-panel shadow-panel">
      <header className="flex h-12 items-center gap-2 border-b border-line px-4">
        <StatusGlyph
          status={issues.length ? "warning" : "passed"}
          label={issues.length ? t("hasIssues") : t("valid")}
        />
        <h3 className="min-w-0 flex-1 truncate px-1.5 text-[14px] font-semibold text-ink">
          {rule.name || t("newLogicName")}
        </h3>
        <RuleMenu name={rule.name} onRemove={onRemove} />
      </header>
      <div className="flex flex-col gap-2 p-4 text-[13px]">
        {names.length ? <p className="text-xs text-ink-3">{names.join(" · ")}</p> : null}
        <p className="text-xs font-medium text-ink-3">{t("expressionLabel")}</p>
        <ul className="flex flex-col gap-1 wrap-anywhere text-ink">
          {(validation?.checks ?? []).map((check) => (
            <li key={check}>{check}</li>
          ))}
        </ul>
        <p className="text-xs text-ink-2">
          {t("onFail")} : {t(rule.severity === "reject" ? "severityReject" : "severityFlag")}
        </p>
        {issues.map((issue) => (
          <p key={issue} className="text-xs text-warn-ink">
            {issue}
          </p>
        ))}
        <p className="text-xs text-ink-3">{t("advancedHint")}</p>
      </div>
    </section>
  );
}
