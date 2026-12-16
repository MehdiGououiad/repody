"use client";

import { useTranslations } from "next-intl";
import { Input } from "@/components/ui/input";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { FieldSelect } from "@/components/workflow/rules/condition-field-select";
import type { TableOption } from "@/lib/rules/document-fields";
import type { Aggregate, AggregateFn } from "@/lib/types";

const AGGREGATES = [
  { value: "sum_rows", key: "aggSumRows" },
  { value: "sum_rows_where", key: "aggSumRowsWhere" },
  { value: "count_rows_where", key: "aggCountRowsWhere" },
] as const satisfies readonly { value: AggregateFn; key: string }[];

/** A sum or a count over a table's rows. */
export function AggregateEditor({
  value,
  tables,
  onChange,
}: {
  value: Aggregate;
  tables: TableOption[];
  onChange: (value: Aggregate) => void;
}) {
  const t = useTranslations("workflows.builder.rules.conditions");
  const columns = tables.find((table) => table.name === value.table)?.columns ?? [];
  const patch = (next: Partial<Aggregate>) => onChange({ ...value, ...next });

  return (
    <div className="flex flex-wrap items-center gap-1">
      <Select
        value={value.fn}
        onValueChange={(fn: string | null) => fn !== null && patch({ fn: fn as AggregateFn })}
      >
        <SelectTrigger className="w-36" aria-label={t("kinds.aggregate")}>
          <SelectValue />
        </SelectTrigger>
        <SelectContent>
          {AGGREGATES.map((option) => (
            <SelectItem key={option.value} value={option.value}>
              {t(option.key)}
            </SelectItem>
          ))}
        </SelectContent>
      </Select>
      <FieldSelect
        value={value.table}
        options={tables.map((table) => ({ name: table.name, type: "object-array" }))}
        onChange={(table) => patch({ table, column: "", filterColumn: "" })}
        placeholder={t("pickTable")}
      />
      {value.fn !== "count_rows_where" ? (
        <FieldSelect
          value={value.column}
          options={columns}
          onChange={(column) => patch({ column })}
          placeholder={t("amountColumn")}
          className="w-32"
        />
      ) : null}
      {value.fn !== "sum_rows" ? (
        <>
          <FieldSelect
            value={value.filterColumn}
            options={columns}
            onChange={(filterColumn) => patch({ filterColumn })}
            placeholder={t("filterColumn")}
            className="w-32"
          />
          <Input
            value={value.filterContains}
            onChange={(event) => patch({ filterContains: event.target.value })}
            placeholder={t("filterContains")}
            className="w-44 font-mono text-xs"
          />
        </>
      ) : null}
    </div>
  );
}
