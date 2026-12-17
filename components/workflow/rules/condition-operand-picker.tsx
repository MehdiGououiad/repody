"use client";

import { useTranslations } from "next-intl";
import { SegmentedControl, SegmentedControlOption } from "@/components/ui/segmented-control";
import { AggregateEditor } from "@/components/workflow/rules/condition-aggregate";
import { FieldSelect } from "@/components/workflow/rules/condition-field-select";
import { LiteralValueInput } from "@/components/workflow/rules/condition-literal-value-input";
import { aggregate, fieldRef, literal, today } from "@/lib/rules/conditions";
import type { FieldOption, TableOption } from "@/lib/rules/document-fields";
import type { LiteralInputKind } from "@/lib/rules/operators";
import { ReceivedDay } from "@/components/workflow/rules/condition-received-day";
import type { ConditionOperand } from "@/lib/types";

export function OperandPicker({
  operand,
  fields,
  tables,
  onChange,
  inputKind,
}: {
  operand: ConditionOperand;
  fields: FieldOption[];
  tables: TableOption[];
  onChange: (operand: ConditionOperand) => void;
  inputKind: LiteralInputKind;
}) {
  const t = useTranslations("workflows.builder.rules.conditions");
  // A choice already made stays visible when the left side stops being a date; the API says why
  // the two cannot be compared.
  const offersToday =
    inputKind === "date" || inputKind === "datetime-local" || operand.kind === "today";
  const offersTable = (inputKind === "number" && tables.length > 0) || operand.kind === "aggregate";

  return (
    <div className="flex flex-wrap items-center gap-1">
      {fields.length > 0 || offersToday || offersTable ? (
        <SegmentedControl
          aria-label={t("right")}
          value={operand.kind}
          onValueChange={(kind) => {
            if (kind === "literal") onChange(literal());
            else if (kind === "today") onChange(today());
            else if (kind === "aggregate") onChange(aggregate(tables[0]?.name));
            else if (kind === "field") onChange(fieldRef(fields[0]?.name));
          }}
        >
          <SegmentedControlOption value="literal">{t("kinds.value")}</SegmentedControlOption>
          {fields.length > 0 ? (
            <SegmentedControlOption value="field">{t("kinds.field")}</SegmentedControlOption>
          ) : null}
          {offersTable ? (
            <SegmentedControlOption value="aggregate">
              {t("kinds.aggregate")}
            </SegmentedControlOption>
          ) : null}
          {offersToday ? (
            <SegmentedControlOption value="today">{t("kinds.today")}</SegmentedControlOption>
          ) : null}
        </SegmentedControl>
      ) : null}
      {operand.kind === "literal" ? (
        <LiteralValueInput
          value={operand.value}
          onChange={(value) => onChange(literal(value))}
          inputKind={inputKind}
        />
      ) : operand.kind === "aggregate" ? (
        <AggregateEditor value={operand} tables={tables} onChange={onChange} />
      ) : operand.kind === "today" ? (
        <ReceivedDay value={operand} onChange={onChange} />
      ) : (
        <FieldSelect
          value={operand.field}
          options={fields}
          onChange={(name) => onChange(fieldRef(name))}
          placeholder={t("pickFieldOrValue")}
        />
      )}
    </div>
  );
}
