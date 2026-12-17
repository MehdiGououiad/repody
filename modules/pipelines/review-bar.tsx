"use client";

import { ChevronRight, ChevronUp, Lock, ShieldCheck, Undo2, XCircle } from "lucide-react";
import { useTranslations } from "next-intl";
import { useId } from "react";
import { AppLink } from "@/components/ui/app-link";
import { Button } from "@/components/ui/button";
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible";
import { Field, FieldDescription, FieldError, FieldLabel } from "@/components/ui/field";
import { Input, Textarea } from "@/components/ui/input";
import { pathWords } from "./review-draft";
import { Change } from "./review-summary";
import type { Review } from "./use-review";

/** The corrections about to be sent, each with the reason the history will keep. */
function Corrections({ review }: Readonly<{ review: Review }>) {
  const t = useTranslations("cases");
  const { corrections } = review;
  if (corrections.length === 0) return null;
  return (
    <Collapsible>
      <CollapsibleTrigger className="group text-xs">
        <ChevronUp
          className="transition-transform duration-150 group-data-open:rotate-180"
          aria-hidden
        />
        {t("stagedOverridesTitle", { count: corrections.length })}
      </CollapsibleTrigger>
      <CollapsibleContent>
        <ul className="mt-2 max-h-60 divide-y divide-line overflow-y-auto rounded-lg border border-line text-xs">
          {corrections.map((correction) => {
            const name = pathWords(correction.path, (number) => t("lineNumber", { number }));
            return (
              <li key={correction.path} className="flex flex-col gap-1.5 px-3 py-2">
                <span className="flex items-start justify-between gap-2">
                  <span className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-0.5">
                    <span className="font-medium text-ink">{name}</span>
                    <Change before={correction.before} after={correction.after} />
                  </span>
                  <Button
                    type="button"
                    variant="ghost"
                    size="xs"
                    disabled={review.busy}
                    aria-label={t("undoCorrection", { field: name })}
                    onClick={() => review.undo(correction)}
                  >
                    <Undo2 className="size-3" aria-hidden />
                    <span>{t("undo")}</span>
                  </Button>
                </span>
                <Input
                  compact
                  className="text-xs"
                  aria-label={t("reasonFor", { field: name })}
                  value={correction.reason ?? review.reasonOf(correction)}
                  maxLength={2000}
                  disabled={review.busy}
                  onChange={(event) => review.setReason(correction.path, event.target.value)}
                />
              </li>
            );
          })}
        </ul>
      </CollapsibleContent>
    </Collapsible>
  );
}

/** The decision, in the same place on every case. */
export function ReviewBar({
  review,
  nextHref,
}: Readonly<{ review: Review; nextHref: string | null }>) {
  const t = useTranslations("cases");
  const ownWorkId = useId();
  const { approval, guard, busy, rulesAgainst } = review;
  if (!approval) return null;

  const next = nextHref ? (
    <Button variant="primary" size="sm" render={<AppLink href={nextHref} />}>
      <span>{t("nextCase")}</span>
      <ChevronRight className="size-3.5" aria-hidden />
    </Button>
  ) : null;
  const waitsForMaker =
    approval.status === "waiting_maker" || approval.status === "returned_to_maker";

  let content;
  if (guard.canMake) {
    content = (
      <>
        <Corrections review={review} />
        <div className="flex flex-wrap items-end gap-2">
          <Field name="maker_note" className="min-w-40 flex-1">
            <FieldLabel>{t("reviewNote")}</FieldLabel>
            <Input
              compact
              value={review.note}
              maxLength={4000}
              onChange={(event) => review.setNote(event.target.value)}
              disabled={busy}
            />
          </Field>
          <Button
            type="button"
            variant="primary"
            size="sm"
            data-review-submit=""
            disabled={busy || review.refusedField !== null}
            onClick={() => void review.submit()}
          >
            {t("submitToChecker")}
          </Button>
        </div>
      </>
    );
  } else if (guard.canCheck || guard.selfApprovalBlocked) {
    content = (
      <>
        {guard.selfApprovalBlocked ? (
          <output id={ownWorkId} className="flex items-start gap-2 text-xs text-ink-2">
            <Lock className="mt-0.5 size-3.5 shrink-0" aria-hidden />
            <span>{t("selfApprovalBlocked")}</span>
          </output>
        ) : (
          <Field name="checker_note" invalid={review.noteError ? true : undefined}>
            <FieldLabel>{t("checkerNote")}</FieldLabel>
            <Textarea
              className="min-h-14"
              value={review.note}
              maxLength={4000}
              onChange={(event) => review.setNote(event.target.value)}
              placeholder={t("checkerNotePlaceholder")}
              disabled={busy}
            />
            {review.noteError ? (
              <FieldError match>{review.noteError}</FieldError>
            ) : (
              <FieldDescription>
                {rulesAgainst > 0
                  ? t("checkerNoteRules", { count: rulesAgainst })
                  : t("checkerNoteHint")}
              </FieldDescription>
            )}
          </Field>
        )}
        <div className="flex flex-wrap items-center gap-2">
          <Button
            type="button"
            variant={guard.canCheck ? "primary" : "secondary"}
            size="sm"
            disabled={!guard.canCheck || busy}
            focusableWhenDisabled={guard.selfApprovalBlocked}
            aria-describedby={guard.selfApprovalBlocked ? ownWorkId : undefined}
            onClick={() => void review.decide("approved")}
          >
            <ShieldCheck className="size-3.5" aria-hidden />
            <span>{t("approve")}</span>
          </Button>
          {guard.canCheck ? (
            <>
              <Button
                type="button"
                variant="secondary"
                size="sm"
                disabled={busy}
                onClick={() => void review.decide("returned_to_maker")}
              >
                <Undo2 className="size-3.5" aria-hidden />
                <span>{t("returnToMaker")}</span>
              </Button>
              <Button
                type="button"
                variant="danger"
                size="sm"
                disabled={busy}
                onClick={() => void review.decide("rejected")}
              >
                <XCircle className="size-3.5" aria-hidden />
                <span>{t("reject")}</span>
              </Button>
            </>
          ) : (
            next
          )}
        </div>
      </>
    );
  } else {
    let state = null;
    if (approval.status === "approved" || approval.status === "rejected") {
      state = t(`decisionToast.${approval.status}`);
    } else if (approval.status !== "cancelled") {
      state = t(waitsForMaker ? "waitsForCheck" : "waitsForApproval");
    }
    if (!state && !next) return null;
    content = (
      <div className="flex flex-wrap items-center justify-between gap-2">
        <output className="text-xs text-ink-2">{state}</output>
        {next}
      </div>
    );
  }

  return (
    <section
      aria-label={t("tabReview")}
      className="flex shrink-0 flex-col gap-2.5 border-t border-line bg-panel px-5 py-3 max-lg:sticky max-lg:bottom-0 max-lg:z-10"
    >
      {content}
      {review.error ? (
        <p
          role="alert"
          className="rounded-md border border-fail/40 bg-fail-wash px-3 py-2 text-xs text-fail-ink"
        >
          {review.error}
        </p>
      ) : null}
    </section>
  );
}
