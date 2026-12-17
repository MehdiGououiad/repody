"use client";

import { useMutation, useQueryClient } from "@tanstack/react-query";
import { toast } from "@ui-sdk/react/toast";
import { dequal } from "dequal";
import { useRouter } from "next/navigation";
import { useTranslations } from "next-intl";
import { useEffect, useEffectEvent, useMemo, useState } from "react";
import { useCan } from "@/components/auth/access-context";
import type { BuilderStep } from "@/components/workflow/builder/step-nav";
import { ApiError } from "@/lib/api/api-error";
import { saveCoreWorkflow } from "@/lib/api/core-workflows";
import {
  getListWorkflowsQueryKey,
  getListWorkflowVersionsQueryKey,
  publishWorkflow,
} from "@/lib/api/generated/core/workflows/workflows";
import { useErrorMessage } from "@/lib/hooks/use-error-message";
import { confirmAction } from "@/components/ui/overlays";
import { useLeaveGuard } from "@/lib/navigation-guard";
import { isCompleteRule } from "@/lib/rules/conditions";
import { followRenames, missingReference } from "@/lib/rules/references";
import type { DocumentDef, Workflow, CoreWorkflow, WorkflowRule } from "@/lib/types";
import { coreRules, rulesForEditor } from "@/lib/workflow/core-editor";

const AUTOSAVE_MS = 2_500;

interface Draft {
  name: string;
  documents: DocumentDef[];
  rules: WorkflowRule[];
  alwaysApprove: boolean;
}

function autosaveSnapshot(draft: Draft, saved: Draft): Draft | null {
  const rules: WorkflowRule[] = [];
  for (const rule of draft.rules) {
    if (isCompleteRule(rule)) {
      rules.push(rule);
    } else if (saved.rules.some((previous) => previous.id === rule.id)) {
      // Editing an existing rule must never silently delete it from the saved draft.
      return null;
    }
  }
  return { ...draft, rules };
}

export type BuilderSync = "idle" | "saving" | "deploying";

/** Why the last save failed; `stale` when someone else saved this workflow since. */
type SaveError = { reason: string; stale: boolean };

export type SaveState =
  | { kind: "saving" | "deploying" | "saved" | "unsaved" | "viewOnly" }
  | { kind: "failed"; reason: string; stale: boolean };

function saveStateOf(state: {
  canEdit: boolean;
  sync: BuilderSync;
  dirty: boolean;
  saveError: SaveError | null;
}): SaveState {
  if (!state.canEdit) return { kind: "viewOnly" };
  if (state.sync !== "idle") return { kind: state.sync };
  if (!state.dirty) return { kind: "saved" };
  if (state.saveError) return { kind: "failed", ...state.saveError };
  return { kind: "unsaved" };
}

/**
 * Core-owned workflow authoring state: save draft (with optimistic revision concurrency),
 * debounced autosave, and publish immutable versions.
 */
export function useBuilderWorkflow(workflow: Workflow, mode: "new" | "edit" = "edit") {
  const t = useTranslations("workflows.builder");
  const tCommon = useTranslations("common");
  const errorMessage = useErrorMessage();
  const canEdit = useCan("case:write");
  const canPublish = useCan("workflow:publish");
  const router = useRouter();
  const queryClient = useQueryClient();

  const [edited, setEdited] = useState<Draft & { rulesFor: DocumentDef[] }>(() => ({
    name: workflow.name,
    documents: workflow.documents,
    rules: workflow.rules,
    alwaysApprove: workflow.alwaysApprove,
    rulesFor: workflow.documents,
  }));
  // The rules name fields. They follow a field renamed since they were last written.
  const draft = useMemo<Draft>(
    () => ({
      name: edited.name,
      documents: edited.documents,
      rules: followRenames(edited.rules, edited.rulesFor, edited.documents),
      alwaysApprove: edited.alwaysApprove,
    }),
    [edited],
  );
  // A ready-made workflow has a name and nothing saved yet.
  const [saved, setSaved] = useState<Draft>(
    mode === "new" && workflow.name
      ? { name: "", documents: [], rules: [], alwaysApprove: false }
      : draft,
  );
  const dirty = !dequal(draft, saved);

  const [workflowId, setWorkflowId] = useState(workflow.id);
  const [revision, setRevision] = useState<number | null>(
    mode === "edit" ? workflow.revision : null,
  );
  const [publishedVersion, setPublishedVersion] = useState<number | null>(
    workflow.publishedVersion,
  );
  const [savedUnpublished, setSavedUnpublished] = useState(workflow.unpublishedChanges);
  const [step, setStep] = useState<BuilderStep>(0);
  const [sampleFiles, setSampleFiles] = useState<Record<string, File>>({});
  const [saveError, setSaveError] = useState<SaveError | null>(null);

  const saveMutation = useMutation({
    mutationFn: ({
      id,
      expectedRevision,
      name,
      documents,
      rules,
      alwaysApprove,
    }: {
      id: string;
      expectedRevision: number | null;
      name: string;
      documents: DocumentDef[];
      rules: WorkflowRule[];
      alwaysApprove: boolean;
    }) =>
      saveCoreWorkflow(id, expectedRevision, name, {
        documents,
        rules: coreRules(rules),
        locale: workflow.locale ?? undefined,
        timezone: workflow.timezone ?? undefined,
        always_approve: alwaysApprove,
      }),
  });

  const publishMutation = useMutation({
    mutationFn: ({ id, expectedRevision }: { id: string; expectedRevision: number }) =>
      publishWorkflow(id, { expected_revision: expectedRevision }),
  });

  const sync: BuilderSync = publishMutation.isPending
    ? "deploying"
    : saveMutation.isPending
      ? "saving"
      : "idle";
  const saveState = saveStateOf({ canEdit, sync, dirty, saveError });

  const setName = (name: string) => setEdited((previous) => ({ ...previous, name }));
  const setDocuments = (documents: DocumentDef[]) =>
    setEdited((previous) => ({ ...previous, documents }));
  const setRules = (rules: WorkflowRule[]) =>
    setEdited((previous) => ({ ...previous, rules, rulesFor: previous.documents }));

  const setAlwaysApprove = (alwaysApprove: boolean) =>
    setEdited((previous) => ({ ...previous, alwaysApprove }));

  /** Put a published version in the draft. */
  const restore = (name: string, definition: CoreWorkflow["definition"]) => {
    const documents = definition.documents ?? [];
    setEdited({
      name,
      documents,
      rules: rulesForEditor(definition),
      alwaysApprove: definition.always_approve,
      rulesFor: documents,
    });
  };

  const setSampleFile = (docId: string, file: File | null) => {
    setSampleFiles((previous) => {
      if (!file) {
        const next = { ...previous };
        delete next[docId];
        return next;
      }
      return { ...previous, [docId]: file };
    });
  };

  const persist = async (
    snapshot: Draft,
    navigate: boolean,
    leaving = false,
  ): Promise<{ id: string; revision: number }> => {
    if (!snapshot.name.trim()) throw new Error(t("toasts.nameRequired"));
    const missing = missingReference(snapshot.rules, snapshot.documents);
    if (missing) {
      throw new Error(
        t("toasts.ruleFieldMissing", {
          rule: missing.rule.name.trim() || t("toasts.unnamedRule"),
          field: missing.field,
        }),
      );
    }
    if (revision !== null && dequal(snapshot, saved)) {
      return { id: workflowId, revision };
    }
    const stored = await saveMutation.mutateAsync({
      id: workflowId,
      expectedRevision: revision,
      name: snapshot.name,
      documents: snapshot.documents,
      rules: snapshot.rules,
      alwaysApprove: snapshot.alwaysApprove,
    });
    const wasNew = revision === null;
    setWorkflowId(stored.id);
    setRevision(stored.revision);
    setPublishedVersion(stored.published_version);
    setSavedUnpublished(stored.unpublished_changes ?? false);
    if (wasNew && !leaving) {
      const href = `/workflows/${encodeURIComponent(stored.id)}/edit`;
      if (navigate) router.replace(href);
      else window.history.replaceState(null, "", href);
    }
    setSaved(snapshot);
    setSaveError(null);
    void queryClient.invalidateQueries({ queryKey: getListWorkflowsQueryKey() });
    return { id: stored.id, revision: stored.revision };
  };

  const handleSaveDraft = async ({ silent = false } = {}) => {
    if (!canEdit || sync !== "idle") return;
    try {
      const snapshot = silent ? autosaveSnapshot(draft, saved) : draft;
      if (!snapshot) return;
      await persist(snapshot, !silent);
      if (!silent) {
        toast.success(t("toasts.draftSaved"), { description: t("toasts.draftSavedDetail") });
      }
    } catch (error) {
      const reason = errorMessage(error, tCommon("saveFailed"));
      setSaveError({
        reason,
        stale: error instanceof ApiError && error.code === "draft_changed",
      });
      if (!silent) toast.error(reason);
    }
  };

  const confirmLeave = (description: string) =>
    confirmAction({
      title: t("leaveTitle"),
      description,
      confirmLabel: t("leaveConfirm"),
      cancelLabel: t("leaveStay"),
      danger: true,
    });

  /** Save what is left, then leave; ask when it cannot be saved. */
  const leave = async () => {
    if (sync !== "idle") return confirmLeave(t("leaveSaving"));
    try {
      await persist(draft, false, true);
      return true;
    } catch (error) {
      return confirmLeave(t("leaveHint", { reason: errorMessage(error, tCommon("saveFailed")) }));
    }
  };
  useLeaveGuard(dirty && canEdit, leave);

  const handlePublish = async () => {
    if (!canPublish || sync !== "idle") return;
    try {
      const savedDraft = await persist(draft, false);
      const result = await publishMutation.mutateAsync({
        id: savedDraft.id,
        expectedRevision: savedDraft.revision,
      });
      setPublishedVersion(result.version);
      setSavedUnpublished(false);
      setStep(2);
      void queryClient.invalidateQueries({ queryKey: getListWorkflowsQueryKey() });
      void queryClient.invalidateQueries({
        queryKey: getListWorkflowVersionsQueryKey(savedDraft.id),
      });
      void queryClient.invalidateQueries({ queryKey: ["case-published-workflows"] });
      toast.success(t("toasts.deployed"), { description: t("toasts.deployedDetail") });
    } catch (error) {
      toast.error(errorMessage(error, tCommon("saveFailed")));
    }
  };

  const autosave = useEffectEvent(() => void handleSaveDraft({ silent: true }));
  useEffect(() => {
    if (!canEdit || !dirty || sync !== "idle" || !draft.name.trim()) return;
    const timer = setTimeout(autosave, AUTOSAVE_MS);
    return () => clearTimeout(timer);
  }, [canEdit, dirty, sync, draft]);

  return {
    workflowId,
    step,
    setStep,
    name: draft.name,
    setName,
    documents: draft.documents,
    setDocuments,
    rules: draft.rules,
    setRules,
    alwaysApprove: draft.alwaysApprove,
    setAlwaysApprove,
    canEdit,
    canPublish,
    publishedVersion,
    unpublishedChanges: publishedVersion !== null && (dirty || savedUnpublished),
    sync,
    saveState,
    sampleFiles,
    setSampleFiles,
    setSampleFile,
    restore,
    handlePublish,
    handleSaveDraft,
  };
}
