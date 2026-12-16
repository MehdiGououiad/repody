"use client";

import { useTranslations } from "next-intl";
import { SegmentedControl, SegmentedControlOption } from "@/components/ui/segmented-control";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { AggregateEditor } from "@/components/workflow/rules/condition-aggregate";
import { FieldRefPicker } from "@/components/workflow/rules/condition-field-select";
import { aggregate, arithmetic, fieldRef } from "@/lib/rules/conditions";
import type { FieldOption, TableOption } from "@/lib/rules/document-fields";
import type { ArithmeticOp, Catalog, ConditionExpression } from "@/lib/types";

const KINDS = ["field", "arithmetic", "aggregate"] as const;
const ARITHMETIC_OPS: { value: ArithmeticOp; label: string }[] = [
  { value: "+", label: "+" },
  { value: "-", label: "−" },
  { value: "*", label: "×" },
  { value: "/", label: "÷" },
];
/** Switch the left side's kind, keeping the field already chosen where it still fits. */
function switchKind(
  left: ConditionExpression,
  kind: ConditionExpression["kind"],
  tables: TableOption[],
) {
  const field =
    left.kind === "field" ? left.field : left.kind === "arithmetic" ? left.left.field : "";
  if (kind === "field") return fieldRef(field);
  if (kind === "arithmetic") return arithmetic(field);
  return aggregate(tables[0]?.name);
}

/** The left side of a condition: a field, arithmetic on two number fields, or a table aggregate. */
export function ConditionLeft({
  value,
  fields,
  tables,
  catalog,
  onChange,
}: {
  value: ConditionExpression;
  fields: FieldOption[];
  tables: TableOption[];
  catalog: Catalog;
  onChange: (value: ConditionExpression) => void;
}) {
  const t = useTranslations("workflows.builder.rules.conditions");
  const scalars = fields.filter((field) => field.type !== catalog.tableType);
  const numbers = fields.filter((field) => catalog.numberTypes.includes(field.type));
  const available = KINDS.filter(
    (kind) =>
      kind === "field" ||
      kind === value.kind ||
      (kind === "arithmetic" ? numbers.length > 0 : tables.length > 0),
  );

  return (
    <div className="flex flex-wrap items-center gap-1">
      {available.length > 1 ? (
        <SegmentedControl
          aria-label={t("left")}
          value={value.kind}
          onValueChange={(kind) =>
            kind && onChange(switchKind(value, kind as typeof value.kind, tables))
          }
        >
          {available.map((kind) => (
            <SegmentedControlOption key={kind} value={kind}>
              {t(`kinds.${kind}`)}
            </SegmentedControlOption>
          ))}
        </SegmentedControl>
      ) : null}
      {value.kind === "field" ? (
        <FieldRefPicker value={value} fields={scalars} onChange={onChange} />
      ) : null}
      {value.kind === "arithmetic" ? (
        <>
          <FieldRefPicker
            value={value.left}
            fields={numbers}
            onChange={(left) => onChange({ ...value, left })}
          />
          <Select
            value={value.op}
            onValueChange={(op: string | null) =>
              op !== null && onChange({ ...value, op: op as ArithmeticOp })
            }
          >
            <SelectTrigger className="w-14 font-mono" aria-label={t("arithmeticOp")}>
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              {ARITHMETIC_OPS.map((op) => (
                <SelectItem key={op.value} value={op.value} className="font-mono">
                  {op.label}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
          <FieldRefPicker
            value={value.right}
            fields={numbers}
            onChange={(right) => onChange({ ...value, right })}
          />
        </>
      ) : null}
      {value.kind === "aggregate" ? (
        <AggregateEditor value={value} tables={tables} onChange={onChange} />
      ) : null}
    </div>
  );
}
