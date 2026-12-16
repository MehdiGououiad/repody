"use client";

import { Toggle } from "@ui-sdk/react/toggle";
import { MoreHorizontal, Trash2 } from "lucide-react";
import { useTranslations } from "next-intl";
import { Button } from "@/components/ui/button";
import { BareInput, Input } from "@/components/ui/input";
import { Menu, MenuContent, MenuItem, MenuTrigger } from "@/components/ui/menu";
import { confirmAction } from "@/components/ui/overlays";
import { SegmentedControl, SegmentedControlOption } from "@/components/ui/segmented-control";
import { StatusGlyph } from "@/components/ui/status-glyph";
import { catalog } from "@/lib/catalog";
import { docColor } from "@/lib/doc-color";
import { fieldOptions, tableOptions, typeOf } from "@/lib/rules/document-fields";
import { isSameAccount } from "@/lib/rules/operators";
import type { DocumentDef, RuleCheck, RuleScope, RuleSeverity, WorkflowRule } from "@/lib/types";
import { cn } from "@/lib/utils";
import { ConditionBuilder } from "./condition-builder";
import { ScopeToggle } from "./scope-toggle";

const LABEL = "w-28 shrink-0 pt-1.5 text-xs font-medium text-ink-3";

export function RuleCard({
  rule,
  documents,
  validation,
  onSwitchFieldToNumber,
  onChange,
  onRemove,
}: {
  rule: WorkflowRule;
  documents: DocumentDef[];
  validation?: RuleCheck;
  onSwitchFieldToNumber?: (fieldName: string) => void;
  onChange: (patch: Partial<WorkflowRule>) => void;
  onRemove: () => void;
}) {
  const t = useTranslations("workflows.builder.rules");
  const tCommon = useTranslations("common");
  const isCross = rule.scope === "cross";
  const fields = fieldOptions(documents, rule.appliesTo);
  const tables = tableOptions(documents, rule.appliesTo, catalog);
  const issues = validation?.issues ?? [];
  const comparesAmounts = rule.conditions.some(
    (condition) =>
      !isSameAccount(condition) &&
      (condition.operator === "==" || condition.operator === "!=") &&
      (condition.left.kind !== "field" ||
        catalog.numberTypes.includes(typeOf(condition.left.field, fields) ?? "")),
  );

  const switchScope = (scope: RuleScope) => {
    if (scope === "intra") {
      onChange({ scope, appliesTo: rule.appliesTo.slice(0, 1) });
      return;
    }
    const next =
      rule.appliesTo.length >= 2
        ? rule.appliesTo.slice(0, 2)
        : [
            rule.appliesTo[0] ?? documents[0]?.id ?? "",
            documents.find((d) => !rule.appliesTo.includes(d.id))?.id ?? "",
          ].filter(Boolean);
    onChange({ scope, appliesTo: next });
  };
  const toggleDoc = (docId: string) => {
    if (!isCross) {
      onChange({ appliesTo: [docId] });
      return;
    }
    if (rule.appliesTo.includes(docId)) {
      if (rule.appliesTo.length > 2)
        onChange({ appliesTo: rule.appliesTo.filter((d) => d !== docId) });
      return;
    }
    onChange({ appliesTo: [...rule.appliesTo, docId] });
  };

  return (
    <section className="overflow-hidden rounded-xl bg-panel shadow-panel">
      <header className="flex h-12 items-center gap-2 border-b border-line px-4">
        <StatusGlyph
          status={issues.length ? "warning" : "passed"}
          label={issues.length ? t("hasIssues") : t("valid")}
        />
        <BareInput
          value={rule.name}
          onChange={(e) => onChange({ name: e.target.value })}
          placeholder={t("ruleName")}
          aria-label={t("ruleName")}
          className="h-8 min-w-0 flex-1 rounded-md bg-transparent px-1.5 text-[14px] font-semibold text-ink outline-none transition-colors duration-100 placeholder:text-ink-3 hover:bg-hover focus-visible:bg-field focus-visible:shadow-[inset_0_0_0_1px_var(--accent)] focus-visible:outline-none"
        />
        <ScopeToggle scope={rule.scope} onChange={switchScope} canCross={documents.length >= 2} />
        <Menu
          onAction={async () => {
            const yes = await confirmAction({
              title: t("removeTitle", { name: rule.name || t("newLogicName") }),
              description: tCommon("deleteWarning"),
              confirmLabel: tCommon("remove"),
              cancelLabel: tCommon("cancel"),
              danger: true,
            });
            if (yes) onRemove();
          }}
        >
          <MenuTrigger
            render={
              <Button variant="ghost" size="icon-sm" aria-label={t("ruleActions")}>
                <MoreHorizontal />
              </Button>
            }
          />
          <MenuContent align="end">
            <MenuItem value="remove" danger>
              <Trash2 />
              {t("removeRule")}
            </MenuItem>
          </MenuContent>
        </Menu>
      </header>

      <div className="flex flex-col gap-4 p-4">
        <div className="flex gap-3">
          <span className={LABEL}>{isCross ? t("selectTwoDocs") : t("selectOneDoc")}</span>
          {documents.length === 0 ? (
            <p className="pt-1.5 text-sm text-ink-3">{t("noDocsYet")}</p>
          ) : (
            <div className="flex flex-wrap gap-1">
              {documents.map((doc, idx) => {
                const selected = rule.appliesTo.includes(doc.id);
                return (
                  <Toggle
                    key={doc.id}
                    pressed={selected}
                    onPressedChange={() => toggleDoc(doc.id)}
                    className={cn(
                      "flex h-7 cursor-pointer items-center gap-1.5 rounded-md px-2 text-[13px] transition-colors duration-100",
                      selected
                        ? cn(docColor(idx).wash, docColor(idx).ink, "font-medium")
                        : "text-ink-3 shadow-[inset_0_0_0_1px_var(--line-strong)] hover:text-ink",
                    )}
                  >
                    <span className={cn("size-1.5 rounded-full", docColor(idx).dot)} aria-hidden />
                    {doc.documentType || `${t("unnamedDoc")} ${idx + 1}`}
                  </Toggle>
                );
              })}
            </div>
          )}
        </div>

        <div className="flex gap-3">
          <span className={LABEL}>{t("expressionLabel")}</span>
          <div className="flex min-w-0 flex-1 flex-col gap-2">
            <ConditionBuilder
              conditions={rule.conditions}
              fields={fields}
              tables={tables}
              checks={validation?.checks ?? []}
              onSwitchFieldToNumber={onSwitchFieldToNumber}
              onConditionsChange={(conditions) => onChange({ conditions })}
            />
            {issues.length ? (
              <ul className="flex flex-col gap-0.5 text-xs text-warn-ink">
                {issues.map((issue) => (
                  <li key={issue}>{issue}</li>
                ))}
              </ul>
            ) : null}
          </div>
        </div>

        {rule.tolerance || comparesAmounts ? (
          <div className="flex items-center gap-3">
            <label htmlFor={`${rule.id}-tolerance`} className={cn(LABEL, "pt-0")}>
              {t("tolerance")}
            </label>
            <Input
              id={`${rule.id}-tolerance`}
              type="number"
              min={0}
              step="any"
              placeholder="0"
              value={rule.tolerance?.abs ?? ""}
              onChange={(event) =>
                onChange({
                  tolerance: event.target.value ? { abs: event.target.value } : undefined,
                })
              }
              aria-describedby={`${rule.id}-tolerance-hint`}
              className="w-24 font-mono text-xs"
            />
            <span id={`${rule.id}-tolerance-hint`} className="text-xs text-ink-3">
              {t("toleranceHint")}
            </span>
          </div>
        ) : null}

        <div className="flex items-center gap-3">
          <span className={cn(LABEL, "pt-0")}>{t("onFail")}</span>
          <SegmentedControl
            aria-label={t("onFail")}
            value={rule.severity}
            onValueChange={(v) => v && onChange({ severity: v as RuleSeverity })}
          >
            <SegmentedControlOption value="reject">
              <StatusGlyph status="failed" />
              {t("severityReject")}
            </SegmentedControlOption>
            <SegmentedControlOption value="flag">
              <StatusGlyph status="warning" />
              {t("severityFlag")}
            </SegmentedControlOption>
          </SegmentedControl>
        </div>
      </div>
    </section>
  );
}
