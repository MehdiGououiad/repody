"use client";

import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { useFormatter, useTranslations } from "next-intl";
import { use, useState } from "react";
import { AccessProvider } from "@/components/auth/access-context";
import { confirmAction } from "@/components/ui/overlays";
import { ApiError, isTransientApiError } from "@/lib/api/api-error";
import type { FieldOverrideInput, PipelineRunResponse } from "@/lib/api/generated/core/model";
import {
  previewMakerReview,
  submitCheckerDecision,
  submitMakerReview,
} from "@/lib/api/generated/core/approvals/approvals";
import { useErrorMessage } from "@/lib/hooks/use-error-message";
import { useLeaveGuard } from "@/lib/navigation-guard";
import { evaluateFourEyesGuard, isRuleAgainst, ruleNames, type ValueCheck } from "./helpers";
import {
  draftCorrections,
  EMPTY_DRAFT,
  fieldsByPath,
  isPlainList,
  templateField,
  typeValue,
  undoCorrection,
  type Correction,
  type ReviewDraft,
} from "./review-draft";
import type { ApprovalTask, FourEyesDecision } from "./types";

const DECISION_TITLES = {
  approved: "confirmApproveTitle",
  returned_to_maker: "confirmReturnTitle",
  rejected: "confirmRejectTitle",
} as const;

const DECISION_LABELS = {
  approved: "approve",
  returned_to_maker: "returnToMaker",
  rejected: "reject",
} as const;

/** A case's review: the corrections being prepared, what the rules say of them, the decisions. */
export function useReview({
  approval,
  run,
  checks,
  caseRef,
  oidcEnabled,
  onUpdated,
}: {
  approval: ApprovalTask | null;
  run: PipelineRunResponse | undefined;
  checks: ReadonlyMap<string, ValueCheck>;
  caseRef: string;
  oidcEnabled: boolean;
  onUpdated: (next: ApprovalTask) => void;
}) {
  const t = useTranslations("cases");
  const tCommon = useTranslations("common");
  const format = useFormatter();
  const errorMessage = useErrorMessage();
  const access = use(AccessProvider);

  // A draft belongs to the review it was typed in.
  const [held, setHeld] = useState<{ approvalId: string; draft: ReviewDraft } | null>(null);
  const draft = held && held.approvalId === approval?.id ? held.draft : EMPTY_DRAFT;
  const [note, setNote] = useState("");
  const [noteError, setNoteError] = useState<string | null>(null);
  const [actor, setActor] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const devActor = oidcEnabled ? "" : actor.trim();
  const headers = devActor ? { "X-Dev-User": devActor } : undefined;
  const guard = approval
    ? evaluateFourEyesGuard(approval, { ...access, subject: devActor || access.subject })
    : { canMake: false, canCheck: false, selfApprovalBlocked: false };

  const fields = fieldsByPath(approval?.payload_snapshot);
  const corrections = guard.canMake
    ? draftCorrections(draft, fields, (path) => isPlainList(templateField(run, path)?.type))
    : [];

  /** The reason the history keeps when the reviewer writes no other. */
  function usualReason({ path, lines }: Correction) {
    if (lines) return t("reasonLines");
    const reason = checks.get(path)?.reason;
    if (reason === "sign") return t("reasonSign");
    if (reason === "missing" || reason === "required") return t("reasonMissing");
    return t("reasonMisread");
  }

  const overrides: FieldOverrideInput[] = corrections.map((correction) => ({
    field_path: correction.path,
    after_value: correction.after,
    reason: correction.reason?.trim() || usualReason(correction),
  }));

  const preview = useQuery({
    // The reasons and the note change no rule.
    queryKey: [
      "review-preview",
      approval?.id,
      approval?.updated_at,
      corrections.map(({ path, after }) => [path, after]),
    ],
    queryFn: ({ signal }) =>
      previewMakerReview(approval?.id ?? "", { overrides, note: "" }, { headers, signal }),
    enabled: corrections.length > 0,
    placeholderData: keepPreviousData,
    staleTime: Number.POSITIVE_INFINITY,
    retry: (failures, failure) => failures < 2 && isTransientApiError(failure),
  });
  const refused = corrections.length > 0 ? preview.error : null;
  const refusedField =
    refused instanceof ApiError && typeof refused.params?.field === "string"
      ? { path: refused.params.field, type: String(refused.params.type ?? "other") }
      : null;

  function change(next: ReviewDraft) {
    if (approval) setHeld({ approvalId: approval.id, draft: next });
    setError(null);
  }

  useLeaveGuard(corrections.length > 0, () =>
    confirmAction({
      title: t("leaveReviewTitle"),
      description: t("leaveReviewHint"),
      confirmLabel: t("leaveReviewConfirm"),
      cancelLabel: t("leaveReviewStay"),
      danger: true,
    }),
  );

  async function act(action: () => Promise<ApprovalTask | null>) {
    setError(null);
    setBusy(true);
    try {
      const updated = await action();
      if (!updated) return;
      setHeld(null);
      setNote("");
      onUpdated(updated);
    } catch (failure) {
      setError(errorMessage(failure, t("actionFailed")));
    } finally {
      setBusy(false);
    }
  }

  async function submit() {
    if (!approval || !guard.canMake || busy) return;
    const review = { overrides, note: note.trim() };
    await act(async () => {
      const { rule_results: results } = await previewMakerReview(approval.id, review, { headers });
      const against = results.filter(isRuleAgainst);
      if (against.length > 0) {
        const names = run ? ruleNames(run) : null;
        const yes = await confirmAction({
          title: t("confirmRulesTitle", { count: against.length }),
          description: t("confirmRulesDescription", {
            rules: format.list(
              against.map(({ ruleId, expression }) => names?.get(ruleId) || expression),
            ),
          }),
          confirmLabel: t("submitToChecker"),
          cancelLabel: tCommon("cancel"),
        });
        if (!yes) return null;
      }
      return submitMakerReview(approval.id, review, { headers });
    });
  }

  const rulesAgainst = (approval?.rule_results ?? []).filter(isRuleAgainst).length;

  async function decide(decision: FourEyesDecision) {
    if (!approval || !guard.canCheck || busy) return;
    const trimmed = note.trim();
    if ((decision !== "approved" || rulesAgainst > 0) && !trimmed) {
      setNoteError(
        decision === "approved"
          ? t("checkerNoteRules", { count: rulesAgainst })
          : t("checkerNoteRequired"),
      );
      return;
    }
    const yes = await confirmAction({
      title: t(DECISION_TITLES[decision]),
      description: t("confirmDecisionDescription", {
        ref: caseRef,
        overrides: approval.overrides.length,
      }),
      confirmLabel: t(DECISION_LABELS[decision]),
      cancelLabel: tCommon("cancel"),
      danger: decision === "rejected",
    });
    if (!yes) return;
    await act(() =>
      submitCheckerDecision(
        approval.id,
        { decision, note: trimmed, expected_updated_at: approval.updated_at },
        { headers },
      ),
    );
  }

  return {
    approval,
    guard,
    busy,
    error: error ?? (refused && !refusedField ? errorMessage(refused, t("actionFailed")) : null),
    draft,
    corrections,
    reasonOf: usualReason,
    refusedField,
    /** The rules on the values as corrected so far. */
    ruleResults: corrections.length > 0 && !refused ? preview.data?.rule_results : undefined,
    checking: corrections.length > 0 && preview.isFetching,
    rulesAgainst,
    note,
    noteError,
    setNote(next: string) {
      setNote(next);
      setNoteError(null);
    },
    actor,
    setActor,
    type: (path: string, text: string) =>
      change(typeValue(draft, path, text, fields.get(path)?.value)),
    setReason: (path: string, reason: string) =>
      change({ ...draft, reasons: { ...draft.reasons, [path]: reason } }),
    undo: (correction: Correction) => change(undoCorrection(draft, correction)),
    addLine: (table: string) =>
      change({ ...draft, added: { ...draft.added, [table]: (draft.added[table] ?? 0) + 1 } }),
    toggleLine: (line: string) =>
      change({
        ...draft,
        removed: draft.removed.includes(line)
          ? draft.removed.filter((other) => other !== line)
          : [...draft.removed, line],
      }),
    field: (path: string) => templateField(run, path),
    submit,
    decide,
  };
}

export type Review = ReturnType<typeof useReview>;
