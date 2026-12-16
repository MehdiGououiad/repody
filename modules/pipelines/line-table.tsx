import { useTranslations } from "next-intl";
import { StatusGlyph } from "@/components/ui/status-glyph";
import { cn } from "@/lib/utils";
import {
  isUnconfirmed,
  type FlattenedField,
  type LineTable as Lines,
  type ValueCheck,
} from "./helpers";
import { FieldValue } from "./field-value";
import type { ApprovalTask } from "./types";

/** A list of the document as the table it was read from. */
export function LineTable({
  lines: { name, columns, items },
  checks,
  overrideByPath,
  locatedPath,
  actionLabel,
  onPick,
}: Readonly<{
  lines: Lines;
  checks: ReadonlyMap<string, ValueCheck>;
  overrideByPath: ReadonlyMap<string, ApprovalTask["overrides"][number]>;
  locatedPath?: string | null;
  actionLabel: (field: string) => string;
  onPick?: (row: FlattenedField) => void;
}>) {
  const t = useTranslations("cases");

  const cell = (row: FlattenedField) => {
    const before = overrideByPath.get(row.path);
    return (
      <>
        {isUnconfirmed(checks.get(row.path)) ? (
          <StatusGlyph status="warning" label={t("unconfirmedValue")} className="size-3 shrink-0" />
        ) : null}
        {before ? (
          <span className="text-ink-3 line-through">
            <FieldValue value={before.before_value} />
          </span>
        ) : null}
        <span dir="auto" className={cn("font-mono", before ? "text-pass-ink" : "text-ink-2")}>
          <FieldValue value={row.value} />
        </span>
      </>
    );
  };

  return (
    <div className="overflow-x-auto">
      <table className="w-full text-start text-xs">
        <caption className="px-3 pt-2 pb-1 text-start font-mono text-ink">
          {name} <span className="tabular-nums text-ink-3">({items.length})</span>
        </caption>
        <thead className="text-ink-3">
          <tr>
            {columns.map((column) => (
              <th
                key={column}
                scope="col"
                className="px-3 py-1.5 text-start font-medium whitespace-nowrap"
              >
                {column}
              </th>
            ))}
          </tr>
        </thead>
        <tbody className="divide-y divide-line">
          {items.map(({ index, cells }) => (
            <tr key={index}>
              {columns.map((column) => {
                const row = cells.get(column);
                return (
                  <td
                    key={column}
                    className={cn(
                      "min-w-16 px-3 py-1.5 align-top",
                      row && isUnconfirmed(checks.get(row.path)) && "bg-warn-wash/60",
                      row && row.path === locatedPath && "bg-selected",
                    )}
                  >
                    {row && onPick ? (
                      <button
                        type="button"
                        className="flex items-center gap-1.5 text-start hover:underline"
                        aria-pressed={row.path === locatedPath}
                        onClick={() => onPick(row)}
                      >
                        {cell(row)}
                        <span className="sr-only">{actionLabel(column)}</span>
                      </button>
                    ) : null}
                    {row && !onPick ? (
                      <span className="flex items-center gap-1.5">{cell(row)}</span>
                    ) : null}
                  </td>
                );
              })}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
