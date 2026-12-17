"use client";

import { ArrowRight, ChevronDown } from "lucide-react";
import { useFormatter, useTranslations } from "next-intl";
import { Person } from "@/components/shared/person";
import { Button } from "@/components/ui/button";
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible";
import { Field, FieldDescription, FieldLabel } from "@/components/ui/field";
import { Input } from "@/components/ui/input";
import { StatusGlyph } from "@/components/ui/status-glyph";
import { cn } from "@/lib/utils";
import { caseStatusToGlyph } from "./helpers";
import { FieldValue } from "./field-value";
import { pathWords } from "./review-draft";
import type { ApprovalTask } from "./types";
import type { Review } from "./use-review";

/** A value before and after its correction. A table says how many lines it had and has. */
export function Change({ before, after }: Readonly<{ before: unknown; after: unknown }>) {
  const t = useTranslations("cases");
  const shown = (value: unknown) =>
    Array.isArray(value) && value.some((item) => typeof item === "object") ? (
      t("lineCount", { count: value.length })
    ) : (
      <FieldValue value={value === "" ? null : value} />
    );
  return (
    <span className="inline-flex flex-wrap items-center gap-1.5 font-mono wrap-anywhere">
      <span className="text-ink-3 line-through">{shown(before)}</span>
      <ArrowRight className="size-3 shrink-0 text-ink-3" aria-hidden />
      <span className="font-medium text-pass-ink">{shown(after)}</span>
    </span>
  );
}

function Decision({
  title,
  person,
  date,
  note,
}: Readonly<{ title: string; person: string | null; date: string | null; note: string }>) {
  const format = useFormatter();
  return (
    <div>
      <dt className="text-ink-3">{title}</dt>
      <dd className="text-ink">
        {person ? <Person id={person} /> : "—"}
        {date ? (
          <span className="ms-1.5 text-ink-3">
            · {format.dateTime(new Date(date), { dateStyle: "short", timeStyle: "short" })}
          </span>
        ) : null}
      </dd>
      {note ? (
        <dd dir="auto" className="mt-0.5 whitespace-pre-wrap break-words text-ink-2">
          {note}
        </dd>
      ) : null}
    </div>
  );
}

/** Who checked the case, who decided, and what they wrote. */
export function DecisionReceipt({ approval }: Readonly<{ approval: ApprovalTask }>) {
  const t = useTranslations("cases");
  return (
    <section
      className={cn(
        "flex flex-col gap-2 rounded-lg border p-3.5 text-xs",
        approval.status === "approved"
          ? "border-pass/40 bg-pass-wash/50"
          : "border-fail/40 bg-fail-wash/50",
      )}
    >
      <h3 className="flex items-center gap-2 font-semibold text-ink">
        <StatusGlyph status={caseStatusToGlyph(approval.status)} />
        {t("decisionReceiptTitle")}
      </h3>
      <dl className="grid gap-1.5 sm:grid-cols-2">
        <Decision
          title={t("receiptMaker")}
          person={approval.maker_sub}
          date={approval.maker_decided_at}
          note={approval.maker_note}
        />
        <Decision
          title={t("receiptChecker")}
          person={approval.checker_sub}
          date={approval.checker_decided_at}
          note={approval.checker_note}
        />
      </dl>
    </section>
  );
}

/** What the other person wrote for whoever must act now. */
export function ColleagueNote({ approval }: Readonly<{ approval: ApprovalTask }>) {
  const t = useTranslations("cases");
  const { status, maker_note: checked, checker_note: decided } = approval;
  const text =
    status === "waiting_checker" ? checked : status === "returned_to_maker" ? decided : "";
  if (!text) return null;
  return (
    <section className="rounded-lg border border-line bg-raised px-3.5 py-2.5 text-xs">
      <h3 className="font-semibold text-ink">
        {t(status === "waiting_checker" ? "makerNoteTitle" : "checkerNoteTitle")}
      </h3>
      <p dir="auto" className="mt-1 whitespace-pre-wrap break-words text-ink-2">
        {text}
      </p>
    </section>
  );
}

/** The corrections already sent. Picking one shows its place on the document. */
export function SentCorrections({
  overrides,
  onLocate,
}: Readonly<{ overrides: ApprovalTask["overrides"]; onLocate?: (path: string) => void }>) {
  const t = useTranslations("cases");
  if (overrides.length === 0) return null;
  return (
    <section className="shrink-0 overflow-hidden rounded-lg border border-line bg-panel text-xs shadow-panel">
      <h3 className="border-b border-line px-3.5 py-2 text-[13px] font-semibold text-ink">
        {t("recordedOverrides", { count: overrides.length })}
      </h3>
      <ul className="divide-y divide-line">
        {overrides.map((item) => {
          const name = pathWords(item.field_path, (number) => t("lineNumber", { number }));
          return (
            <li key={item.id} className="flex flex-col gap-0.5 px-3.5 py-2">
              <span className="flex flex-wrap items-center gap-x-2 gap-y-0.5">
                {onLocate ? (
                  <button
                    type="button"
                    className="font-medium text-ink underline-offset-2 hover:underline"
                    onClick={() => onLocate(item.field_path)}
                  >
                    {name}
                    <span className="sr-only"> {t("seeOnDocument")}</span>
                  </button>
                ) : (
                  <span className="font-medium text-ink">{name}</span>
                )}
                <Change before={item.before_value} after={item.after_value} />
              </span>
              <span dir="auto" className="text-ink-3">
                {item.reason}
              </span>
            </li>
          );
        })}
      </ul>
    </section>
  );
}

/** Without a sign-in, a developer plays both people. */
export function DevActor({
  review,
  subject,
}: Readonly<{ review: Review; subject: string | null }>) {
  const t = useTranslations("cases");
  const { actor, setActor } = review;
  return (
    <Collapsible className="shrink-0 rounded-lg border border-dashed border-line bg-raised/60 px-3 py-2">
      <CollapsibleTrigger className="group w-full justify-between text-xs text-ink-3 hover:text-ink">
        <span className="flex items-center gap-1.5">
          {t("devActorToggle")}
          {actor.trim() ? (
            <code className="rounded bg-selected px-1.5 py-0.5 font-mono text-2xs text-ink">
              {actor.trim()}
            </code>
          ) : null}
        </span>
        <ChevronDown
          className="size-3.5 transition-transform duration-150 group-data-open:rotate-180"
          aria-hidden
        />
      </CollapsibleTrigger>
      <CollapsibleContent className="pt-2.5">
        <Field name="dev_actor">
          <FieldLabel>{t("devActorLabel")}</FieldLabel>
          <Input
            compact
            value={actor}
            onChange={(event) => setActor(event.target.value)}
            placeholder={subject || "checker@local"}
            autoComplete="off"
          />
          <div className="flex flex-wrap items-center gap-1.5 pt-1">
            {["maker@local", "checker@local"].map((name) => (
              <Button
                key={name}
                type="button"
                variant="ghost"
                size="xs"
                onClick={() => setActor(name)}
              >
                {name}
              </Button>
            ))}
            {actor ? (
              <Button type="button" variant="ghost" size="xs" onClick={() => setActor("")}>
                {t("devActorReset")}
              </Button>
            ) : null}
          </div>
          <FieldDescription>{t("devActorHint")}</FieldDescription>
        </Field>
      </CollapsibleContent>
    </Collapsible>
  );
}
