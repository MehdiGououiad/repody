"use client";

import { useFormatter, useTranslations } from "next-intl";
import { useId, useState } from "react";
import { BareInput, BareTextarea, inlineFieldClass } from "@/components/ui/input";
import { Select, SelectContent, SelectItem, SelectTrigger } from "@/components/ui/select";
import { cn } from "@/lib/utils";
import { formatNumber } from "./field-value";
import { editableText } from "./review-draft";
import type { Review } from "./use-review";

const EMPTY = "__empty__";
const NUMBERS = ["number", "integer"];

/** To the next value to correct, or to the button that sends them all. */
function goToNext(from: HTMLElement) {
  const inputs = [...document.querySelectorAll<HTMLElement>("[data-review-value]")];
  const next =
    inputs[inputs.indexOf(from) + 1] ?? document.querySelector<HTMLElement>("[data-review-submit]");
  next?.focus();
}

/** A value of the document, corrected where it is read. */
export function ValueInput({
  path,
  value,
  label,
  review,
  onFocus,
}: Readonly<{
  path: string;
  value: unknown;
  /** What the value is, for people who cannot see its row. */
  label: string;
  review: Review;
  onFocus?: () => void;
}>) {
  const t = useTranslations("cases");
  const format = useFormatter();
  const errorId = useId();
  const [typing, setTyping] = useState<string | null>(null);
  const saved = review.draft.values[path];
  const found = review.field(path);
  const isNumber = typeof value === "number" || NUMBERS.includes(found?.type ?? "");
  const refused = review.refusedField?.path === path ? review.refusedField : null;
  const read = typeof value === "number" ? formatNumber(format, value) : editableText(value);
  const error = refused ? (
    <span id={errorId} role="alert" className="px-1.5 text-fail-ink">
      {t("valueRefused", { type: refused.type })}
    </span>
  ) : null;

  const choices =
    found?.type === "enum"
      ? found.field.enumValues
      : found?.type === "boolean"
        ? ["true", "false"]
        : null;
  if (choices) {
    const current = saved ?? editableText(value);
    const choiceLabel = (choice: string) =>
      found?.type === "boolean" ? t(choice === "true" ? "yes" : "no") : choice;
    return (
      <span className="flex min-w-24 flex-col gap-0.5">
        <Select
          value={current || EMPTY}
          onValueChange={(next) => {
            if (next) review.type(path, next === EMPTY ? "" : next);
          }}
          disabled={review.busy}
        >
          <SelectTrigger
            data-review-value=""
            aria-label={label}
            onFocus={onFocus}
            className={cn(
              "w-full bg-transparent px-1.5 font-mono text-xs shadow-none",
              saved !== undefined && "text-pass-ink",
            )}
          >
            {current ? choiceLabel(current) : "—"}
          </SelectTrigger>
          <SelectContent>
            <SelectItem value={EMPTY}>—</SelectItem>
            {choices.map((choice) => (
              <SelectItem key={choice} value={choice}>
                {choiceLabel(choice)}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
        {error}
      </span>
    );
  }

  const props = {
    "data-review-value": "",
    "aria-label": label,
    "aria-describedby": refused ? errorId : undefined,
    "aria-invalid": refused ? true : undefined,
    dir: "auto" as const,
    disabled: review.busy,
    placeholder: "—",
    value: typing ?? saved ?? read,
    className: cn(
      inlineFieldClass,
      "py-1 font-mono text-xs",
      saved !== undefined && "font-medium text-pass-ink",
      refused && "shadow-[inset_0_0_0_1px_var(--fail)]",
    ),
    onFocus: () => {
      setTyping(saved ?? editableText(value));
      onFocus?.();
    },
    onChange: (event: React.ChangeEvent<HTMLInputElement | HTMLTextAreaElement>) =>
      setTyping(event.target.value),
    onBlur: () => {
      if (typing !== null) review.type(path, typing);
      setTyping(null);
    },
    onKeyDown: (event: React.KeyboardEvent<HTMLInputElement | HTMLTextAreaElement>) => {
      if (event.nativeEvent.isComposing) return;
      if (event.key === "Enter" && !event.shiftKey) {
        event.preventDefault();
        goToNext(event.currentTarget);
      }
      if (event.key === "Escape") setTyping(editableText(value));
    },
  };
  return (
    <span className="flex min-w-24 flex-col gap-0.5">
      {isNumber ? (
        <BareInput {...props} inputMode="decimal" autoComplete="off" />
      ) : (
        <BareTextarea {...props} rows={1} />
      )}
      {error}
    </span>
  );
}
