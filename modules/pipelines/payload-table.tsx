"use client";

import { Pencil } from "lucide-react";
import { useTranslations } from "next-intl";
import { useState } from "react";
import { Button } from "@/components/ui/button";
import { SegmentedControl, SegmentedControlOption } from "@/components/ui/segmented-control";
import { StatusGlyph } from "@/components/ui/status-glyph";
import { cn } from "@/lib/utils";
import {
  documentLabel,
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
import type { ApprovalTask } from "./types";

function CheckMark({ check }: Readonly<{ check: ValueCheck }>) {
  const t = useTranslations("cases");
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

/** A dot-path that wraps after a dot before it breaks a word. */
function FieldName({ name }: Readonly<{ name: string }>) {
  const leaf = name.lastIndexOf(".") + 1;
  return (
    <>
      {name.slice(0, leaf)}
      <wbr />
      {name.slice(leaf)}
    </>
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

/** The case's values, each with what the document says about it and the reviewer's correction. */
export function PayloadTable({
  rows,
  checks,
  overrides,
  onOverride,
  locatedPath,
  onLocate,
}: Readonly<{
  rows: readonly FlattenedField[];
  checks: ReadonlyMap<string, ValueCheck>;
  overrides: ApprovalTask["overrides"];
  onOverride?: (row: FlattenedField) => void;
  /** The value shown on the document. */
  locatedPath?: string | null;
  onLocate?: (row: FlattenedField) => void;
}>) {
  const t = useTranslations("cases");
  const [view, setView] = useState<"all" | "unconfirmed">("all");
  const overrideByPath = new Map(overrides.map((item) => [item.field_path, item]));
  const unconfirmed = rows.filter((row) => isUnconfirmed(checks.get(row.path)));
  const columns = 2 + (checks.size > 0 ? 1 : 0) + (onOverride ? 1 : 0);
  const shown = view === "unconfirmed" && unconfirmed.length > 0 ? unconfirmed : rows;

  return (
    <div className="flex flex-col gap-2">
      {checks.size > 0 ? (
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="min-w-0 text-xs">
            <p className="flex items-center gap-1.5 text-[13px] font-medium text-ink tabular-nums">
              <StatusGlyph status={unconfirmed.length > 0 ? "warning" : "passed"} />
              {t("checksSummary", {
                unconfirmed: unconfirmed.length,
                confirmed: checks.size - unconfirmed.length,
              })}
            </p>
            <p className="text-ink-3">{t("checksHint")}</p>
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
              {onOverride ? (
                <th className="w-24 px-3 py-2 text-end font-medium">{t("colAction")}</th>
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
                if ("lines" in item) {
                  return (
                    <tr key={item.lines.name}>
                      <td colSpan={columns} className="p-0">
                        <LineTable
                          lines={item.lines}
                          checks={checks}
                          overrideByPath={overrideByPath}
                          locatedPath={locatedPath}
                          actionLabel={(field) =>
                            onOverride ? t("overrideFieldAction") : t("viewerShow", { field })
                          }
                          onPick={onOverride ?? onLocate}
                        />
                      </td>
                    </tr>
                  );
                }
                const { row, name } = item;
                const override = overrideByPath.get(row.path);
                const check = checks.get(row.path);
                return (
                  <tr
                    key={row.path}
                    className={cn(
                      "transition-colors hover:bg-hover/60",
                      isUnconfirmed(check) && "bg-warn-wash/35",
                      row.path === locatedPath && "bg-selected",
                    )}
                  >
                    <td className="px-3 py-2 align-top min-w-28 font-mono wrap-anywhere text-ink">
                      <FieldName name={name} />
                    </td>
                    <td className="px-3 py-2 align-top">
                      {override ? (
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
                      ) : (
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
                            onClick={() => onLocate(row)}
                          >
                            <CheckMark check={check} />
                            <span className="sr-only">{t("viewerShow", { field: name })}</span>
                          </Button>
                        ) : null}
                        {check && !onLocate ? <CheckMark check={check} /> : null}
                      </td>
                    ) : null}
                    {onOverride ? (
                      <td className="px-3 py-1 text-end align-top">
                        <Button
                          type="button"
                          variant="ghost"
                          size="xs"
                          onClick={() => onOverride(row)}
                        >
                          <Pencil className="size-3" aria-hidden />
                          <span>{t("overrideFieldAction")}</span>
                        </Button>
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
