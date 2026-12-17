"use client";

import { useTranslations } from "next-intl";
import { useState } from "react";
import { Button } from "@/components/ui/button";
import { SegmentedControl, SegmentedControlOption } from "@/components/ui/segmented-control";
import { StatusGlyph } from "@/components/ui/status-glyph";
import { cn } from "@/lib/utils";
import {
  documentLabel,
  flattenPayload,
  groupLines,
  isUnconfirmed,
  splitDocumentPath,
  unconfirmedMessage,
  valuesAnchor,
  type FlattenedField,
  type ValueCheck,
} from "./helpers";
import { FieldValue } from "./field-value";
import { LineTable } from "./line-table";
import { pathWords } from "./review-draft";
import type { ApprovalTask } from "./types";
import type { Review } from "./use-review";
import { ValueInput } from "./value-input";

function CheckMark({ check, corrected }: Readonly<{ check: ValueCheck; corrected: boolean }>) {
  const t = useTranslations("cases");
  if (corrected) {
    return (
      <span className="inline-flex items-center gap-1.5 text-ink-2">
        <StatusGlyph status="passed" />
        {t("checkCorrected")}
      </span>
    );
  }
  let label = t(unconfirmedMessage(check));
  if (check.status === "confirmed") {
    label =
      check.page === null ? t("checkConfirmed") : t("checkConfirmedPage", { page: check.page });
  }
  const unconfirmed = isUnconfirmed(check);
  return (
    <span
      className={cn(
        "inline-flex items-center gap-1.5",
        unconfirmed ? "font-medium text-warn-ink" : "text-ink-2",
      )}
    >
      <StatusGlyph status={unconfirmed ? "warning" : "passed"} />
      {label}
    </span>
  );
}

/** A pipeline's extracted values under their document's name, which their paths all repeat. */
function groupByDocument(rows: readonly FlattenedField[]) {
  const groups = new Map<string | null, { row: FlattenedField; name: string }[]>();
  for (const row of rows) {
    const { document, name } = splitDocumentPath(row.path);
    const group = groups.get(document);
    if (group) group.push({ row, name });
    else groups.set(document, [{ row, name }]);
  }
  return [...groups].map(([document, group]) => ({ document, rows: group }));
}

/** A table the document has no line of: the reviewer can still add the first one. */
function emptyLines({ row, name }: { row: FlattenedField; name: string }, review: Review | null) {
  const found = review?.field(row.path);
  if (found?.type !== "object-array" || flattenPayload(row.value).length > 0) return null;
  const columns = found.field.children
    .filter(({ children }) => children.length === 0)
    .map((child) => child.name);
  return columns.length > 0 ? { name, columns, items: [] } : null;
}

/** The case's values, each with what the document says about it. A reviewer corrects them here. */
export function PayloadTable({
  rows,
  checks,
  overrides,
  review,
  onEdit,
  locatedPath,
  onLocate,
}: Readonly<{
  rows: readonly FlattenedField[];
  checks: ReadonlyMap<string, ValueCheck>;
  overrides: ApprovalTask["overrides"];
  /** The review in which the reader may correct the values. */
  review: Review | null;
  /** The value shown on the document. */
  locatedPath?: string | null;
  onLocate?: (path: string) => void;
  /** The value being typed, to show it on the document without leaving it. */
  onEdit?: (path: string) => void;
}>) {
  const t = useTranslations("cases");
  const [view, setView] = useState<"all" | "unconfirmed" | null>(null);
  const overrideByPath = new Map(overrides.map((item) => [item.field_path, item]));
  const unconfirmed = rows.filter((row) => isUnconfirmed(checks.get(row.path)));
  // A value corrected now stays in the list, but is no longer to check.
  const left = unconfirmed.filter((row) => review?.draft.values[row.path] === undefined).length;
  const columns = 2 + (checks.size > 0 ? 1 : 0);
  // Whoever corrects starts with what is in doubt; whoever reads sees everything.
  const onlyDoubts = (view ?? (review ? "unconfirmed" : "all")) === "unconfirmed";
  const shown = onlyDoubts && unconfirmed.length > 0 ? unconfirmed : rows;

  return (
    <div className="flex flex-col gap-2">
      {checks.size > 0 ? (
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="min-w-0 text-xs">
            <p className="flex items-center gap-1.5 text-[13px] font-medium text-ink tabular-nums">
              <StatusGlyph status={left > 0 ? "warning" : "passed"} />
              {t("checksSummary", {
                unconfirmed: left,
                confirmed: checks.size - unconfirmed.length,
              })}
            </p>
            <p className="text-ink-3">{t(review ? "correctHint" : "checksHint")}</p>
          </div>
          {unconfirmed.length > 0 ? (
            <SegmentedControl
              aria-label={t("checksFilter")}
              value={shown === unconfirmed ? "unconfirmed" : "all"}
              onValueChange={(next) => {
                if (next === "all" || next === "unconfirmed") setView(next);
              }}
            >
              <SegmentedControlOption value="all">{t("checksFilterAll")}</SegmentedControlOption>
              <SegmentedControlOption value="unconfirmed">
                {t("checksFilterUnconfirmed")}
                <span className="tabular-nums">{unconfirmed.length}</span>
              </SegmentedControlOption>
            </SegmentedControl>
          ) : null}
        </div>
      ) : null}

      <div className="overflow-x-auto rounded-lg border border-line bg-panel shadow-panel">
        <table className="w-full text-start text-xs">
          <thead className="border-b border-line bg-raised text-ink-3">
            <tr>
              <th className="px-3 py-2 text-start font-medium">{t("colField")}</th>
              <th className="px-3 py-2 text-start font-medium">{t("colValue")}</th>
              {checks.size > 0 ? (
                <th className="px-3 py-2 text-start font-medium">{t("colCheck")}</th>
              ) : null}
            </tr>
          </thead>
          {groupByDocument(shown).map(({ document, rows: group }) => (
            <tbody
              key={document ?? ""}
              id={document ? valuesAnchor(document) : undefined}
              className="divide-y divide-line border-b border-line last:border-b-0"
            >
              {document ? (
                <tr className="bg-raised">
                  <th
                    colSpan={columns}
                    scope="rowgroup"
                    className="px-3 py-1.5 text-start font-medium text-ink-2"
                  >
                    {documentLabel(document)}
                  </th>
                </tr>
              ) : null}
              {(shown === rows ? groupLines(group) : group).map((item) => {
                const lines = "lines" in item ? item.lines : emptyLines(item, review);
                if (lines) {
                  return (
                    <tr key={lines.name}>
                      <td colSpan={columns} className="p-0">
                        <LineTable
                          path={document ? `extracted_data.${document}.${lines.name}` : lines.name}
                          lines={lines}
                          checks={checks}
                          overrideByPath={overrideByPath}
                          locatedPath={locatedPath}
                          review={review}
                          onLocate={onLocate}
                          onEdit={onEdit}
                        />
                      </td>
                    </tr>
                  );
                }
                if ("lines" in item) return null;
                const { row } = item;
                const name = pathWords(row.path, (number) => t("lineNumber", { number }));
                const override = overrideByPath.get(row.path);
                const check = checks.get(row.path);
                const corrected =
                  review?.draft.values[row.path] !== undefined &&
                  review.refusedField?.path !== row.path;
                return (
                  <tr
                    key={row.path}
                    className={cn(
                      "transition-colors hover:bg-hover/60",
                      isUnconfirmed(check) && !corrected && "bg-warn-wash/35",
                      row.path === locatedPath && "bg-selected",
                    )}
                  >
                    <td className="px-3 py-2 align-top min-w-28 wrap-anywhere text-ink">{name}</td>
                    <td className={cn("align-top", review ? "px-1.5 py-1" : "px-3 py-2")}>
                      {review ? (
                        <ValueInput
                          path={row.path}
                          value={row.value}
                          label={name}
                          review={review}
                          onFocus={() => onEdit?.(row.path)}
                        />
                      ) : null}
                      {review?.draft.values[row.path] === undefined ? null : (
                        <span className="block px-1.5 font-mono text-ink-3 line-through">
                          <FieldValue value={row.value} />
                        </span>
                      )}
                      {!review && override ? (
                        <div className="flex flex-col gap-0.5">
                          <div className="flex flex-wrap items-center gap-1.5 font-mono">
                            <span className="text-ink-3 line-through">
                              <FieldValue value={override.before_value} />
                            </span>
                            <span className="font-medium text-pass-ink">
                              <FieldValue value={row.value} />
                            </span>
                          </div>
                          <span className="text-ink-3">{override.reason}</span>
                        </div>
                      ) : null}
                      {review || override ? null : (
                        <span dir="auto" className="font-mono wrap-anywhere text-ink-2">
                          <FieldValue value={row.value} />
                        </span>
                      )}
                    </td>
                    {checks.size > 0 ? (
                      <td
                        className={cn(
                          "px-3 align-top whitespace-nowrap",
                          onLocate ? "py-1" : "py-2",
                        )}
                      >
                        {check && onLocate ? (
                          <Button
                            type="button"
                            variant="ghost"
                            size="xs"
                            className="-ms-2 font-normal"
                            aria-pressed={row.path === locatedPath}
                            onClick={() => onLocate(row.path)}
                          >
                            <CheckMark check={check} corrected={corrected} />
                            <span className="sr-only">{t("viewerShow", { field: name })}</span>
                          </Button>
                        ) : null}
                        {check && !onLocate ? (
                          <CheckMark check={check} corrected={corrected} />
                        ) : null}
                      </td>
                    ) : null}
                  </tr>
                );
              })}
            </tbody>
          ))}
        </table>
      </div>
    </div>
  );
}
