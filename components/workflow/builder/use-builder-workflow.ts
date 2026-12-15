"use client";

import { useMutation, useQueryClient } from "@tanstack/react-query";
import { toast } from "@ui-sdk/react/toast";
import { dequal } from "dequal";
import { useRouter } from "next/navigation";
import { useTranslations } from "next-intl";
import { useEffect, useEffectEvent, useState } from "react";
import { useCan } from "@/components/auth/access-context";
import type { BuilderStep } from "@/components/workflow/builder/step-nav";
import { saveCoreWorkflow } from "@/lib/api/core-workflows";
import {
  getListWorkflowsQueryKey,
  publishWorkflow,
} from "@/lib/api/generated/core/workflows/workflows";
import { useUnsavedChangesWarning } from "@/lib/hooks/use-unsaved-changes-warning";
import { useErrorMessage } from "@/lib/hooks/use-error-message";
import { hasCompleteConditions } from "@/lib/rules/conditions";
import type { DocumentDef, Workflow, WorkflowRule } from "@/lib/types";

const AUTOSAVE_MS = 2_500;

interface Draft {
  name: string;
  documents: DocumentDef[];
  rules: WorkflowRule[];
}

function autosaveSnapshot(draft: Draft, saved: Draft): Draft | null {
  const rules: WorkflowRule[] = [];
  for (const rule of draft.rules) {
    if (hasCompleteConditions(rule.conditions)) {
      rules.push(rule);
    } else if (saved.rules.some((previous) => previous.id === rule.id)) {
      // Editing an existing rule must never silently delete it from the saved draft.
      return null;
    }
  }
  return { ...draft, rules };
}

export type BuilderSync = "idle" | "saving" | "deploying";

export type SaveState =
  | { kind: "saving" | "deploying" | "saved" | "unsaved" | "viewOnly" }
  | { kind: "failed"; reason: string };

function saveStateOf(state: {
  canEdit: boolean;
  sync: BuilderSync;
  dirty: boolean;
  saveError: string | null;
}): SaveState {
  if (!state.canEdit) return { kind: "viewOnly" };
  if (state.sync !== "idle") return { kind: state.sync };
  if (!state.dirty) return { kind: "saved" };
  if (state.saveError) return { kind: "failed", reason: state.saveError };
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
  const router = useRouter();
  const queryClient = useQueryClient();

  const [draft, setDraft] = useState<Draft>(() => ({
    name: workflow.name,
    documents: workflow.documents,
    rules: workflow.rules,
  }));
  const [saved, setSaved] = useState<Draft>(draft);
  const dirty = !dequal(draft, saved);

  const [workflowId, setWorkflowId] = useState(workflow.id);
  const [revision, setRevision] = useState<number | null>(
    mode === "edit" ? workflow.revision : null,
  );
  const [publishedVersion, setPublishedVersion] = useState<number | null>(
    workflow.publishedVersion,
  );
  const [step, setStep] = useState<BuilderStep>(0);
  const [sampleFiles, setSampleFiles] = useState<Record<string, File>>({});
  const [saveError, setSaveError] = useState<string | null>(null);

  const saveMutation = useMutation({
    mutationFn: ({
      id,
      expectedRevision,
      name,
      documents,
      rules,
    }: {
      id: string;
      expectedRevision: number | null;
      name: string;
      documents: DocumentDef[];
      rules: WorkflowRule[];
    }) =>
      saveCoreWorkflow(id, expectedRevision, name, {
        documents,
        rules,
        locale: workflow.locale ?? undefined,
        timezone: workflow.timezone ?? undefined,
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
  useUnsavedChangesWarning(dirty && canEdit);

  const update =
    <K extends keyof Draft>(key: K) =>
    (value: Draft[K]) =>
      setDraft((previous) => ({ ...previous, [key]: value }));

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
  ): Promise<{ id: string; revision: number }> => {
    if (!snapshot.name.trim()) throw new Error(t("toasts.nameRequired"));
    if (revision !== null && dequal(snapshot, saved)) {
      return { id: workflowId, revision };
    }
    const stored = await saveMutation.mutateAsync({
      id: workflowId,
      expectedRevision: revision,
      name: snapshot.name,
      documents: snapshot.documents,
      rules: snapshot.rules,
    });
    const wasNew = revision === null;
    setWorkflowId(stored.id);
    setRevision(stored.revision);
    setPublishedVersion(stored.published_version);
    if (wasNew) {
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
      setSaveError(reason);
      if (!silent) toast.error(reason);
    }
  };

  const handlePublish = async () => {
    if (!canEdit || sync !== "idle") return;
    try {
      const savedDraft = await persist(draft, false);
      const result = await publishMutation.mutateAsync({
        id: savedDraft.id,
        expectedRevision: savedDraft.revision,
      });
      setPublishedVersion(result.version);
      setStep(2);
      void queryClient.invalidateQueries({ queryKey: getListWorkflowsQueryKey() });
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
    setName: update("name"),
    documents: draft.documents,
    setDocuments: update("documents"),
    rules: draft.rules,
    setRules: update("rules"),
    canEdit,
    deployed: publishedVersion !== null,
    publishedVersion,
    sync,
    saveState,
    sampleFiles,
    setSampleFiles,
    setSampleFile,
    handlePublish,
    handleSaveDraft,
  };
}
