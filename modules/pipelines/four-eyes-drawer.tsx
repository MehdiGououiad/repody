"use client";

import { toast } from "@ui-sdk/react/toast";
import {
  ArrowRight,
  Check,
  ChevronDown,
  Copy,
  Lock,
  Plus,
  ShieldCheck,
  Trash2,
  Undo2,
  XCircle,
} from "lucide-react";
import { useFormatter, useTranslations } from "next-intl";
import { use, useId, useMemo, useState } from "react";
import { AccessProvider } from "@/components/auth/access-context";
import { Person } from "@/components/shared/person";
import { Button } from "@/components/ui/button";
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible";
import { Field, FieldDescription, FieldError, FieldLabel } from "@/components/ui/field";
import { Input, Textarea } from "@/components/ui/input";
import { confirmAction } from "@/components/ui/overlays";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { StatusGlyph } from "@/components/ui/status-glyph";
import { Tabs, TabsList, TabsPanel, TabsTab } from "@/components/ui/tabs";
import { Tooltip } from "@/components/ui/tooltip";
import { useCopyToClipboard } from "@/lib/hooks/use-copy-to-clipboard";
import { cn, shortId } from "@/lib/utils";
import type { PipelineRunResponse, ReviewReason } from "@/lib/api/generated/core/model";
import {
  previewMakerReview,
  submitCheckerDecision,
  submitMakerReview,
} from "@/lib/api/generated/core/approvals/approvals";
import {
  caseStatusToGlyph,
  correctionValue,
  evaluateFourEyesGuard,
  extractCrossModuleLinks,
  reviewableFields,
  formatFieldValue,
  isRuleAgainst,
  ruleNames,
  statusToneClass,
} from "./helpers";
import { FieldValue } from "./field-value";
import { WaitingReasons } from "./waiting-reasons";
import type { ApprovalTask, FourEyesDecision } from "./types";
import { useErrorMessage } from "@/lib/hooks/use-error-message";

type StagedOverride = {
  id: string;
  field_path: string;
  before_value: unknown;
  after_value: unknown;
  reason: string;
};

/** What the other person wrote for whoever must act now. */
function noteToRead({ status, maker_note, checker_note }: ApprovalTask) {
  if (status === "waiting_checker" && maker_note) {
    return { title: "makerNoteTitle", text: maker_note } as const;
  }
  if (status === "returned_to_maker" && checker_note) {
    return { title: "checkerNoteTitle", text: checker_note } as const;
  }
  return null;
}

const CUSTOM_FIELD_SENTINEL = "__custom__";

export function FourEyesDrawer({
  caseRef,
  approval,
  run,
  waitingFor,
  oidcEnabled,
  selectedOverrideField,
  onUpdated,
}: {
  caseRef: string;
  approval: ApprovalTask;
  /** The run under review, for the names of its rules. */
  run: PipelineRunResponse | undefined;
  waitingFor: readonly ReviewReason[];
  oidcEnabled: boolean;
  selectedOverrideField?: { path: string; value: unknown; seq: number } | null;
  onUpdated: (next: ApprovalTask) => void;
}) {
  const t = useTranslations("cases");
  const tCommon = useTranslations("common");
  const errorMessage = useErrorMessage();
  const format = useFormatter();

  const flattened = useMemo(
    () => reviewableFields(approval.payload_snapshot),
    [approval.payload_snapshot],
  );
  const fieldLookup = useMemo(
    () => new Map(flattened.map((entry) => [entry.path, entry])),
    [flattened],
  );

  const [roleTab, setRoleTab] = useState<"maker" | "checker">(
    approval.status === "waiting_checker" ? "checker" : "maker",
  );
  const [selectedPath, setSelectedPath] = useState<string>(
    flattened[0]?.path ?? CUSTOM_FIELD_SENTINEL,
  );
  const [customPath, setCustomPath] = useState("");
  const [afterValue, setAfterValue] = useState("");
  const [overrideReason, setOverrideReason] = useState("");
  const [overrideReasonError, setOverrideReasonError] = useState<string | null>(null);
  const [stagedOverrides, setStagedOverrides] = useState<StagedOverride[]>([]);
  const [makerNote, setMakerNote] = useState("");
  const [checkerNote, setCheckerNote] = useState("");
  const [checkerNoteError, setCheckerNoteError] = useState<string | null>(null);
  const [devActorOpen, setDevActorOpen] = useState(false);
  const [actorOverride, setActorOverride] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const { copied, copy: copyHash } = useCopyToClipboard(1_500);

  const [lastOverrideSeq, setLastOverrideSeq] = useState(0);
  if (selectedOverrideField && selectedOverrideField.seq !== lastOverrideSeq) {
    setLastOverrideSeq(selectedOverrideField.seq);
    setRoleTab("maker");
    if (fieldLookup.has(selectedOverrideField.path)) {
      setSelectedPath(selectedOverrideField.path);
    } else {
      setSelectedPath(CUSTOM_FIELD_SENTINEL);
      setCustomPath(selectedOverrideField.path);
    }
    setAfterValue(formatFieldValue(selectedOverrideField.value));
    setOverrideReasonError(null);
  }

  const access = use(AccessProvider);
  const effectiveActor = (!oidcEnabled && actorOverride.trim()) || access.subject;
  const guard = evaluateFourEyesGuard(approval, { ...access, subject: effectiveActor });
  const selfApprovalHintId = useId();
  const devHeaders =
    !oidcEnabled && actorOverride.trim() ? { "X-Dev-User": actorOverride.trim() } : undefined;

  const activeFieldPath = selectedPath === CUSTOM_FIELD_SENTINEL ? customPath.trim() : selectedPath;
  const activeBeforeEntry = activeFieldPath ? fieldLookup.get(activeFieldPath) : undefined;
  const rulesAgainst = (approval.rule_results ?? []).filter(isRuleAgainst).length;
  const isTerminal = approval.status === "approved" || approval.status === "rejected";

  async function handleCopyHash() {
    const ok = await copyHash(approval.payload_sha256);
    if (ok) {
      toast.success(t("hashCopied"));
    } else {
      toast.error(t("copyFailed"));
    }
  }

  function handleStageOverride() {
    if (!guard.canMake || busy) return;
    setOverrideReasonError(null);
    if (!activeFieldPath) {
      setOverrideReasonError(t("overrideFieldRequired"));
      return;
    }
    if (!overrideReason.trim()) {
      setOverrideReasonError(t("overrideReasonRequired"));
      return;
    }
    const parsedAfter = correctionValue(activeFieldPath, afterValue, activeBeforeEntry?.value);
    setStagedOverrides((prev) => [
      ...prev.filter((item) => item.field_path !== activeFieldPath),
      {
        id: shortId(),
        field_path: activeFieldPath,
        before_value: activeBeforeEntry?.value ?? null,
        after_value: parsedAfter,
        reason: overrideReason.trim(),
      },
    ]);
    setAfterValue("");
    setOverrideReason("");
  }

  function handleRemoveStaged(id: string) {
    setStagedOverrides((prev) => prev.filter((item) => item.id !== id));
  }

  async function handleMakerSubmit(event: React.FormEvent) {
    event.preventDefault();
    if (!guard.canMake || busy) return;
    setError(null);
    setOverrideReasonError(null);

    const pendingOverrides: Array<{ field_path: string; after_value: unknown; reason: string }> =
      stagedOverrides.map((item) => ({
        field_path: item.field_path,
        after_value: item.after_value,
        reason: item.reason,
      }));

    const hasInlineDraft = afterValue.trim().length > 0 || overrideReason.trim().length > 0;
    if (hasInlineDraft) {
      if (!activeFieldPath) {
        setOverrideReasonError(t("overrideFieldRequired"));
        return;
      }
      if (!overrideReason.trim()) {
        setOverrideReasonError(t("overrideReasonRequired"));
        return;
      }
      pendingOverrides.push({
        field_path: activeFieldPath,
        after_value: correctionValue(activeFieldPath, afterValue, activeBeforeEntry?.value),
        reason: overrideReason.trim(),
      });
    }

    const review = { overrides: pendingOverrides, note: makerNote.trim() };
    setBusy(true);
    try {
      const preview = await previewMakerReview(approval.id, review, { headers: devHeaders });
      const against = preview.rule_results.filter(isRuleAgainst);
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
        if (!yes) return;
      }
      const updated = await submitMakerReview(approval.id, review, { headers: devHeaders });
      setStagedOverrides([]);
      setAfterValue("");
      setOverrideReason("");
      setMakerNote("");
      onUpdated(updated);
      setRoleTab("checker");
      toast.success(t("makerSubmitted"));
    } catch (err) {
      setError(errorMessage(err, t("actionFailed")));
    } finally {
      setBusy(false);
    }
  }

  async function handleCheckerDecision(decision: FourEyesDecision) {
    if (!guard.canCheck || busy) return;
    setError(null);
    setCheckerNoteError(null);

    const trimmedNote = checkerNote.trim();
    if ((decision !== "approved" || rulesAgainst > 0) && !trimmedNote) {
      setCheckerNoteError(
        decision === "approved"
          ? t("checkerNoteRules", { count: rulesAgainst })
          : t("checkerNoteRequired"),
      );
      return;
    }

    const decisionTitle =
      decision === "approved"
        ? t("confirmApproveTitle")
        : decision === "returned_to_maker"
          ? t("confirmReturnTitle")
          : t("confirmRejectTitle");
    const confirmLabel =
      decision === "approved"
        ? t("approve")
        : decision === "returned_to_maker"
          ? t("returnToMaker")
          : t("reject");

    const yes = await confirmAction({
      title: decisionTitle,
      description: t("confirmDecisionDescription", {
        ref: caseRef,
        overrides: (approval.overrides ?? []).length,
        hash: approval.payload_sha256.slice(0, 12),
      }),
      confirmLabel,
      cancelLabel: tCommon("cancel"),
      danger: decision === "rejected",
    });
    if (!yes) return;

    setBusy(true);
    try {
      const updated = await submitCheckerDecision(
        approval.id,
        { decision, note: trimmedNote, expected_updated_at: approval.updated_at },
        { headers: devHeaders },
      );
      setCheckerNote("");
      onUpdated(updated);
      toast.success(t(`decisionToast.${decision}`));
    } catch (err) {
      setError(errorMessage(err, t("actionFailed")));
    } finally {
      setBusy(false);
    }
  }

  const checkerButtons = (
    <div className="flex flex-wrap gap-2">
      <Button
        type="button"
        variant="primary"
        size="sm"
        disabled={!guard.canCheck || busy}
        focusableWhenDisabled={guard.selfApprovalBlocked}
        aria-describedby={guard.selfApprovalBlocked ? selfApprovalHintId : undefined}
        onClick={() => void handleCheckerDecision("approved")}
      >
        <ShieldCheck className="size-3.5" aria-hidden />
        <span>{t("approve")}</span>
      </Button>
      <Button
        type="button"
        variant="secondary"
        size="sm"
        disabled={!guard.canCheck || busy}
        onClick={() => void handleCheckerDecision("returned_to_maker")}
      >
        <Undo2 className="size-3.5" aria-hidden />
        <span>{t("returnToMaker")}</span>
      </Button>
      <Button
        type="button"
        variant="danger"
        size="sm"
        disabled={!guard.canCheck || busy}
        onClick={() => void handleCheckerDecision("rejected")}
      >
        <XCircle className="size-3.5" aria-hidden />
        <span>{t("reject")}</span>
      </Button>
    </div>
  );

  const colleagueNote = noteToRead(approval);
  const [fraudLink] = extractCrossModuleLinks(approval.payload_snapshot);
  const fraudAnalysisId = fraudLink?.id ?? null;
  // Before anything is read there is no value to correct.
  const canCorrect = flattened.length > 0 || Boolean(selectedOverrideField);

  return (
    <section className="relative flex h-full flex-col gap-4 overflow-y-auto bg-panel p-5">
      <div className="flex flex-wrap items-start justify-between gap-3 border-b border-line pb-3">
        <div className="min-w-0">
          <h2 className="text-[15px] font-semibold text-ink">{t("fourEyesTitle")}</h2>
        </div>
        <span
          className={cn(
            "inline-flex items-center gap-1.5 rounded-full border px-2.5 py-0.5 text-xs font-medium",
            statusToneClass(approval.status),
          )}
        >
          <StatusGlyph status={caseStatusToGlyph(approval.status)} className="size-3" />
          <span>{t(`statusLabels.${approval.status}`)}</span>
        </span>
      </div>

      {isTerminal ? null : (
        <WaitingReasons reasons={waitingFor} fraudAnalysisId={fraudAnalysisId} />
      )}

      {colleagueNote ? (
        <div className="rounded-lg border border-line bg-raised px-3.5 py-2.5 text-xs">
          <h3 className="font-semibold text-ink">{t(colleagueNote.title)}</h3>
          <p dir="auto" className="mt-1 whitespace-pre-wrap break-words text-ink-2">
            {colleagueNote.text}
          </p>
        </div>
      ) : null}

      {isTerminal ? (
        <div
          className={cn(
            "flex flex-col gap-2 rounded-lg border p-3.5 text-xs",
            approval.status === "approved"
              ? "border-pass/40 bg-pass-wash/50"
              : "border-fail/40 bg-fail-wash/50",
          )}
        >
          <div className="flex items-center gap-2 font-semibold text-ink">
            <StatusGlyph status={caseStatusToGlyph(approval.status)} />
            <span>{t("decisionReceiptTitle")}</span>
          </div>
          <dl className="grid gap-1.5 sm:grid-cols-2">
            <div>
              <dt className="text-ink-3">{t("receiptMaker")}</dt>
              <dd className="text-ink">
                {approval.maker_sub ? <Person id={approval.maker_sub} /> : "—"}
                {approval.maker_decided_at ? (
                  <span className="ms-1.5 font-sans text-ink-3">
                    ·{" "}
                    {format.dateTime(new Date(approval.maker_decided_at), {
                      dateStyle: "short",
                      timeStyle: "short",
                    })}
                  </span>
                ) : null}
              </dd>
              {approval.maker_note ? (
                <dd className="mt-0.5 text-ink-2">{approval.maker_note}</dd>
              ) : null}
            </div>
            <div>
              <dt className="text-ink-3">{t("receiptChecker")}</dt>
              <dd className="text-ink">
                {approval.checker_sub ? <Person id={approval.checker_sub} /> : "—"}
                {approval.checker_decided_at ? (
                  <span className="ms-1.5 font-sans text-ink-3">
                    ·{" "}
                    {format.dateTime(new Date(approval.checker_decided_at), {
                      dateStyle: "short",
                      timeStyle: "short",
                    })}
                  </span>
                ) : null}
              </dd>
              {approval.checker_note ? (
                <dd className="mt-0.5 text-ink-2">{approval.checker_note}</dd>
              ) : null}
            </div>
          </dl>
        </div>
      ) : null}

      {!oidcEnabled ? (
        <Collapsible
          open={devActorOpen}
          onOpenChange={setDevActorOpen}
          className="rounded-lg border border-dashed border-line bg-raised/60 px-3 py-2"
        >
          <CollapsibleTrigger className="w-full justify-between text-xs text-ink-3 hover:text-ink">
            <span className="flex items-center gap-1.5">
              <span>{t("devActorToggle")}</span>
              {actorOverride.trim() ? (
                <code className="rounded bg-selected px-1.5 py-0.5 font-mono text-2xs text-ink">
                  {actorOverride.trim()}
                </code>
              ) : null}
            </span>
            <ChevronDown
              className={cn(
                "size-3.5 transition-transform duration-150",
                devActorOpen && "rotate-180",
              )}
              aria-hidden
            />
          </CollapsibleTrigger>
          <CollapsibleContent className="pt-2.5">
            <Field name="dev_actor">
              <FieldLabel>{t("devActorLabel")}</FieldLabel>
              <Input
                compact
                value={actorOverride}
                onChange={(e) => setActorOverride(e.target.value)}
                placeholder={access.subject || "checker@local"}
                autoComplete="off"
              />
              <div className="flex flex-wrap items-center gap-1.5 pt-1">
                <Button
                  type="button"
                  variant="ghost"
                  size="xs"
                  onClick={() => setActorOverride("maker@local")}
                >
                  maker@local
                </Button>
                <Button
                  type="button"
                  variant="ghost"
                  size="xs"
                  onClick={() => setActorOverride("checker@local")}
                >
                  checker@local
                </Button>
                {actorOverride ? (
                  <Button
                    type="button"
                    variant="ghost"
                    size="xs"
                    onClick={() => setActorOverride("")}
                  >
                    {t("devActorReset")}
                  </Button>
                ) : null}
              </div>
              <FieldDescription>{t("devActorHint")}</FieldDescription>
            </Field>
          </CollapsibleContent>
        </Collapsible>
      ) : null}

      {(approval.overrides ?? []).length > 0 ? (
        <div className="flex flex-col gap-1.5">
          <h3 className="eyebrow text-ink-2">
            {t("recordedOverrides", { count: (approval.overrides ?? []).length })}
          </h3>
          <div className="overflow-x-auto rounded-lg border border-line bg-raised">
            <table className="w-full text-start text-xs">
              <thead className="border-b border-line text-ink-3">
                <tr>
                  <th className="px-3 py-2 text-start font-medium">{t("colField")}</th>
                  <th className="px-3 py-2 text-start font-medium">{t("colBefore")}</th>
                  <th className="px-3 py-2 text-start font-medium">{t("colAfter")}</th>
                  <th className="px-3 py-2 text-start font-medium">{t("colReason")}</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-line">
                {(approval.overrides ?? []).map((ov) => (
                  <tr key={ov.id}>
                    <td className="px-3 py-2 font-mono text-ink">{ov.field_path}</td>
                    <td className="px-3 py-2 font-mono text-ink-3 line-through">
                      <FieldValue value={ov.before_value} />
                    </td>
                    <td className="px-3 py-2 font-mono text-pass-ink">
                      <FieldValue value={ov.after_value} />
                    </td>
                    <td className="px-3 py-2 text-ink-2">{ov.reason}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      ) : null}

      <Tabs
        value={roleTab}
        onValueChange={(next) => {
          if (next === "maker" || next === "checker") setRoleTab(next);
        }}
      >
        <TabsList variant="segmented">
          <TabsTab value="maker">{t("tabMaker")}</TabsTab>
          <TabsTab value="checker">{t("tabChecker")}</TabsTab>
        </TabsList>

        <TabsPanel value="maker" className="pt-3.5">
          <form onSubmit={handleMakerSubmit} className="flex flex-col gap-3.5">
            {canCorrect ? (
              <div className="flex flex-col gap-3 rounded-lg border border-line bg-raised p-3.5">
                <div className="flex items-center justify-between gap-2">
                  <h3 className="eyebrow text-ink-2">{t("structuredOverrideTitle")}</h3>
                  <span className="text-xs text-ink-3">{t("structuredOverrideHint")}</span>
                </div>

                <div className="grid gap-3 sm:grid-cols-2">
                  <Field name="override_path">
                    <FieldLabel>{t("overrideField")}</FieldLabel>
                    <Select
                      value={selectedPath}
                      onValueChange={(next) => {
                        if (!next) return;
                        setSelectedPath(next);
                        const entry = fieldLookup.get(next);
                        if (entry) setAfterValue(entry.displayValue);
                        setOverrideReasonError(null);
                      }}
                      disabled={!guard.canMake || busy}
                    >
                      <SelectTrigger className="h-7 w-full" aria-label={t("overrideField")}>
                        <SelectValue placeholder={t("selectFieldPlaceholder")} />
                      </SelectTrigger>
                      <SelectContent>
                        {flattened.map((entry) => (
                          <SelectItem key={entry.path} value={entry.path}>
                            <span className="truncate font-mono text-xs">{entry.path}</span>
                          </SelectItem>
                        ))}
                        <SelectItem value={CUSTOM_FIELD_SENTINEL}>
                          {t("customFieldOption")}
                        </SelectItem>
                      </SelectContent>
                    </Select>
                  </Field>

                  <Field name="override_value">
                    <FieldLabel>{t("overrideValue")}</FieldLabel>
                    <Input
                      compact
                      value={afterValue}
                      onChange={(e) => setAfterValue(e.target.value)}
                      placeholder="1050.00"
                      className="font-mono text-xs"
                      disabled={!guard.canMake || busy}
                    />
                  </Field>
                </div>

                {selectedPath === CUSTOM_FIELD_SENTINEL ? (
                  <Field name="custom_override_path">
                    <FieldLabel>{t("customFieldLabel")}</FieldLabel>
                    <Input
                      compact
                      value={customPath}
                      onChange={(e) => setCustomPath(e.target.value)}
                      placeholder="invoice.total"
                      className="font-mono text-xs"
                      disabled={!guard.canMake || busy}
                    />
                  </Field>
                ) : null}

                {activeFieldPath && (activeBeforeEntry || afterValue.trim()) ? (
                  <div className="flex flex-wrap items-center gap-2 rounded-md border border-line bg-panel px-2.5 py-1.5 font-mono text-xs">
                    <span className="text-ink-3">{activeFieldPath}:</span>
                    <span className="text-ink-3 line-through">
                      <FieldValue value={activeBeforeEntry?.value} />
                    </span>
                    <ArrowRight className="size-3 shrink-0 text-ink-3" aria-hidden />
                    <span className="font-medium text-pass-ink">
                      {afterValue.trim() ? afterValue : "—"}
                    </span>
                  </div>
                ) : null}

                <Field name="override_reason" invalid={overrideReasonError ? true : undefined}>
                  <FieldLabel>{t("overrideReason")}</FieldLabel>
                  <Input
                    compact
                    value={overrideReason}
                    onChange={(e) => {
                      setOverrideReason(e.target.value);
                      if (overrideReasonError) setOverrideReasonError(null);
                    }}
                    placeholder={t("overrideReasonPlaceholder")}
                    disabled={!guard.canMake || busy}
                  />
                  {overrideReasonError ? (
                    <FieldError match>{overrideReasonError}</FieldError>
                  ) : null}
                </Field>

                <div className="flex justify-end">
                  <Button
                    type="button"
                    variant="secondary"
                    size="xs"
                    disabled={!guard.canMake || busy || !activeFieldPath}
                    onClick={handleStageOverride}
                  >
                    <Plus className="size-3" aria-hidden />
                    <span>{t("stageOverride")}</span>
                  </Button>
                </div>
              </div>
            ) : null}

            {stagedOverrides.length > 0 ? (
              <div className="flex flex-col gap-1.5 rounded-lg border border-line bg-raised p-3">
                <span className="eyebrow text-ink-2">
                  {t("stagedOverridesTitle", { count: stagedOverrides.length })}
                </span>
                <ul className="divide-y divide-line">
                  {stagedOverrides.map((ov) => (
                    <li
                      key={ov.id}
                      className="flex items-start justify-between gap-2 py-2 first:pt-1 last:pb-0 text-xs"
                    >
                      <div className="min-w-0 space-y-0.5">
                        <div className="flex flex-wrap items-center gap-1.5 font-mono">
                          <span className="font-medium text-ink">{ov.field_path}</span>
                          <span className="text-ink-3 line-through">
                            <FieldValue value={ov.before_value} />
                          </span>
                          <ArrowRight className="size-3 text-ink-3" aria-hidden />
                          <span className="text-pass-ink">
                            <FieldValue value={ov.after_value} />
                          </span>
                        </div>
                        <p className="text-ink-3">{ov.reason}</p>
                      </div>
                      <Button
                        type="button"
                        variant="ghost"
                        size="icon-xs"
                        aria-label={t("removeStagedOverride")}
                        onClick={() => handleRemoveStaged(ov.id)}
                        disabled={busy}
                      >
                        <Trash2 className="size-3.5 text-ink-3" aria-hidden />
                      </Button>
                    </li>
                  ))}
                </ul>
              </div>
            ) : null}

            <Field name="maker_note">
              <FieldLabel>{t("reviewNote")}</FieldLabel>
              <Textarea
                value={makerNote}
                onChange={(e) => setMakerNote(e.target.value)}
                disabled={!guard.canMake || busy}
              />
            </Field>

            <div className="flex justify-end">
              <Button type="submit" variant="primary" size="sm" disabled={!guard.canMake || busy}>
                {t("submitToChecker")}
              </Button>
            </div>
          </form>
        </TabsPanel>

        <TabsPanel value="checker" className="pt-3.5">
          <div className="flex flex-col gap-3.5">
            {guard.selfApprovalBlocked ? (
              <output
                id={selfApprovalHintId}
                className="flex items-start gap-2 rounded-lg border border-warn/40 bg-warn-wash p-3 text-xs text-warn-ink"
              >
                <Lock className="mt-0.5 size-3.5 shrink-0" aria-hidden />
                <span>{t("selfApprovalBlocked")}</span>
              </output>
            ) : null}

            {approval.maker_sub ? (
              <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-line bg-raised px-3 py-2 text-xs">
                <span className="text-ink-3">{t("submittedByMaker")}</span>
                <span className="text-ink">
                  <Person id={approval.maker_sub} />
                </span>
              </div>
            ) : null}

            <Field name="checker_note" invalid={checkerNoteError ? true : undefined}>
              <FieldLabel>{t("checkerNote")}</FieldLabel>
              <Textarea
                value={checkerNote}
                onChange={(e) => {
                  setCheckerNote(e.target.value);
                  if (checkerNoteError) setCheckerNoteError(null);
                }}
                placeholder={t("checkerNotePlaceholder")}
                disabled={!guard.canCheck || busy}
              />
              <FieldDescription>
                {rulesAgainst > 0
                  ? t("checkerNoteRules", { count: rulesAgainst })
                  : t("checkerNoteHint")}
              </FieldDescription>
              {checkerNoteError ? <FieldError match>{checkerNoteError}</FieldError> : null}
            </Field>

            {checkerButtons}
          </div>
        </TabsPanel>
      </Tabs>

      {error ? (
        <p
          role="alert"
          className="rounded-md border border-fail/40 bg-fail-wash px-3 py-2 text-xs text-fail-ink"
        >
          {error}
        </p>
      ) : null}

      <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-line bg-raised px-3 py-2 text-xs">
        <span className="font-medium text-ink-3">{t("payloadHash")}</span>
        <div className="flex items-center gap-1.5">
          <Tooltip label={approval.payload_sha256}>
            <code className="font-mono text-ink-2">{approval.payload_sha256.slice(0, 20)}…</code>
          </Tooltip>
          <Tooltip label={t("copyHash")}>
            <Button
              type="button"
              variant="ghost"
              size="icon-xs"
              onClick={() => void handleCopyHash()}
              aria-label={t("copyHash")}
            >
              {copied ? <Check className="text-pass-ink" /> : <Copy />}
            </Button>
          </Tooltip>
        </div>
      </div>
    </section>
  );
}
