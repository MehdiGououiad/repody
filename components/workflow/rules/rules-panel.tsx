"use client";

import { Plus } from "lucide-react";
import { useTranslations } from "next-intl";
import { Button } from "@/components/ui/button";
import { useRuleValidation } from "@/lib/hooks/use-rule-validation";
import type { DocumentDef, WorkflowRule } from "@/lib/types";
import { newRule } from "@/lib/workflow/new-items";
import { AdvancedRuleCard } from "./advanced-rule-card";
import { RuleCard } from "./rule-card";

export function RulesPanel({
  rules,
  documents,
  onSwitchFieldToNumber,
  onChange,
}: {
  rules: WorkflowRule[];
  documents: DocumentDef[];
  onSwitchFieldToNumber?: (fieldName: string) => void;
  onChange: (rules: WorkflowRule[]) => void;
}) {
  const t = useTranslations("workflows.builder.rules");
  const validationById = useRuleValidation(documents, rules);
  const updateRule = (id: string, patch: Partial<WorkflowRule>) =>
    onChange(rules.map((r) => (r.id === id ? { ...r, ...patch } : r)));

  return (
    <div className="flex flex-col gap-6">
      <div>
        <h2 className="text-[15px] font-semibold text-ink">{t("title")}</h2>
        <p className="mt-1 text-[13px] text-ink-3">{t("hint")}</p>
      </div>
      {rules.length ? (
        <div className="flex flex-col gap-3">
          {rules.map((rule) =>
            rule.advanced ? (
              <AdvancedRuleCard
                key={rule.id}
                rule={rule}
                documents={documents}
                validation={validationById[rule.id]}
                onRemove={() => onChange(rules.filter((r) => r.id !== rule.id))}
              />
            ) : (
              <RuleCard
                key={rule.id}
                rule={rule}
                documents={documents}
                validation={validationById[rule.id]}
                onSwitchFieldToNumber={onSwitchFieldToNumber}
                onChange={(patch) => updateRule(rule.id, patch)}
                onRemove={() => onChange(rules.filter((r) => r.id !== rule.id))}
              />
            ),
          )}
        </div>
      ) : (
        <p className="rounded-lg bg-raised px-4 py-6 text-[13px] text-ink-3 shadow-panel">
          {t("emptyActive")}
        </p>
      )}
      <Button
        variant="secondary"
        className="self-start"
        onClick={() => onChange([...rules, newRule(documents)])}
      >
        <Plus />
        {t("addLogic")}
      </Button>
    </div>
  );
}
