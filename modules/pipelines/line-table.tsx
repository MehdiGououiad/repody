import { Plus, RotateCcw, Trash2 } from "lucide-react";
import { useTranslations } from "next-intl";
import { Button } from "@/components/ui/button";
import { StatusGlyph } from "@/components/ui/status-glyph";
import { Tooltip } from "@/components/ui/tooltip";
import { cn } from "@/lib/utils";
import {
  documentLabel,
  isUnconfirmed,
  type FlattenedField,
  type LineTable as Lines,
  type ValueCheck,
} from "./helpers";
import { FieldValue } from "./field-value";
import type { ApprovalTask } from "./types";
import type { Review } from "./use-review";
import { ValueInput } from "./value-input";

/** A list of the document as the table it was read from, corrected in place during a review. */
export function LineTable({
  path: table,
  lines: { name, columns, items },
  checks,
  overrideByPath,
  locatedPath,
  review,
  onEdit,
  onLocate,
}: Readonly<{
  path: string;
  lines: Lines;
  checks: ReadonlyMap<string, ValueCheck>;
  overrideByPath: ReadonlyMap<string, ApprovalTask["overrides"][number]>;
  locatedPath?: string | null;
  /** The review in which the reader may correct the lines. */
  review: Review | null;
  onLocate?: (path: string) => void;
  /** The value being typed, to show it on the document without leaving it. */
  onEdit?: (path: string) => void;
}>) {
  const t = useTranslations("cases");
  const added = review?.draft.added[table] ?? 0;
  const next = Math.max(-1, ...items.map(({ index }) => Number(index))) + 1;
  const rows = [
    ...items,
    ...Array.from({ length: added }, (_, index) => ({
      index: String(next + index),
      cells: new Map<string, FlattenedField>(),
    })),
  ];
  const changed = overrideByPath.get(table);
  const refused = review?.refusedField?.path === table;

  const shownCell = (row: FlattenedField) => {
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

  function renderCell(path: string, column: string, line: number, row?: FlattenedField) {
    if (review) {
      return (
        <ValueInput
          path={path}
          value={row?.value ?? null}
          label={t("lineCell", { column: documentLabel(column), line })}
          review={review}
          onFocus={row ? () => onEdit?.(path) : undefined}
        />
      );
    }
    if (!row) return null;
    return onLocate ? (
      <button
        type="button"
        className="flex items-center gap-1.5 text-start hover:underline"
        aria-pressed={path === locatedPath}
        onClick={() => onLocate(path)}
      >
        {shownCell(row)}
        <span className="sr-only">{t("viewerShow", { field: column })}</span>
      </button>
    ) : (
      <span className="flex items-center gap-1.5">{shownCell(row)}</span>
    );
  }

  return (
    <div className="overflow-x-auto">
      <table className="w-full text-start text-xs">
        <caption className="px-3 pt-2 pb-1 text-start font-medium text-ink">
          {documentLabel(name)}{" "}
          <span className="font-normal tabular-nums text-ink-3">({items.length})</span>
          {changed ? (
            <span className="ms-2 font-normal text-pass-ink">{t("linesCorrected")}</span>
          ) : null}
          {refused ? (
            <span role="alert" className="ms-2 font-normal text-fail-ink">
              {t("linesRefused")}
            </span>
          ) : null}
        </caption>
        <thead className="text-ink-3">
          <tr>
            {columns.map((column) => (
              <th
                key={column}
                scope="col"
                className="px-3 py-1.5 text-start font-medium whitespace-nowrap"
              >
                {documentLabel(column)}
              </th>
            ))}
            {review ? (
              <th scope="col" className="w-8">
                <span className="sr-only">{t("colAction")}</span>
              </th>
            ) : null}
          </tr>
        </thead>
        <tbody className="divide-y divide-line">
          {rows.map(({ index, cells }) => {
            const linePath = `${table}.${index}`;
            const line = Number(index) + 1;
            const isAdded = line > next;
            const gone = Boolean(review?.draft.removed.includes(linePath));
            const action = gone ? t("restoreLine", { line }) : t("removeLine", { line });
            return (
              <tr key={index} className={cn(isAdded && "bg-pass-wash/40")}>
                {columns.map((column) => {
                  const row = cells.get(column);
                  return (
                    <td
                      key={column}
                      className={cn(
                        "min-w-16 align-top",
                        review && !gone ? "px-1.5 py-1" : "px-3 py-1.5",
                        row && isUnconfirmed(checks.get(row.path)) && "bg-warn-wash/60",
                        row && row.path === locatedPath && "bg-selected",
                      )}
                    >
                      {gone ? (
                        <span className="font-mono text-ink-3 line-through">
                          <FieldValue value={row?.value} />
                        </span>
                      ) : (
                        renderCell(`${linePath}.${column}`, column, line, row)
                      )}
                    </td>
                  );
                })}
                {review ? (
                  <td className="px-1 py-1 text-end align-top">
                    <Tooltip label={action}>
                      <Button
                        type="button"
                        variant="ghost"
                        size="icon-xs"
                        aria-label={action}
                        disabled={review.busy}
                        onClick={() => review.toggleLine(linePath)}
                      >
                        {gone ? <RotateCcw aria-hidden /> : <Trash2 aria-hidden />}
                      </Button>
                    </Tooltip>
                  </td>
                ) : null}
              </tr>
            );
          })}
        </tbody>
      </table>
      {review ? (
        <div className="px-1.5 py-1">
          <Button
            type="button"
            variant="ghost"
            size="xs"
            disabled={review.busy}
            onClick={() => review.addLine(table)}
          >
            <Plus className="size-3" aria-hidden />
            <span>{t("addLine")}</span>
          </Button>
        </div>
      ) : null}
    </div>
  );
}
