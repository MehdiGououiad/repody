"use client";

import { useMutation, useQueryClient } from "@tanstack/react-query";
import { toast } from "@ui-sdk/react/toast";
import { dequal } from "dequal";
import { useRouter } from "next/navigation";
import { useTranslations } from "next-intl";
import { useEffect, useEffectEvent, useState } from "react";
import { useCan } from "@/components/auth/access-context";
import type { BuilderStep } from "@/components/workflow/builder/step-nav";
import { $api } from "@/lib/api/browser";
import { publishCoreWorkflow, saveCoreWorkflow } from "@/lib/api/core-workflows";
import { useUnsavedChangesWarning } from "@/lib/hooks/use-unsaved-changes-warning";
import { errorMessage } from "@/lib/query/get-query-client";
import { isComplete } from "@/lib/rules/conditions";
import type { DocumentDef, Workflow, WorkflowRule } from "@/lib/types";
import type { CoreEditorSession } from "@/lib/workflow/core-editor";

const AUTOSAVE_MS = 2_500;

interface Draft {
  name: string;
  documents: DocumentDef[];
  rules: WorkflowRule[];
}

/**
 * What the builder is sending to the server: one thing at a time, so a deploy never races a
 * save and a double click never issues two API keys. See docs/LIFECYCLES.md.
 */
export type BuilderSync = "idle" | "saving" | "deploying";

/** What the header says about the draft: in flight, on the server, edited, refused, or a
 * shared workflow (read-only: saving makes the caller's own copy). */
export type SaveState =
  | { kind: "saving" | "deploying" | "saved" | "unsaved" | "example" | "viewOnly" }
  | { kind: "failed"; reason: string };

function saveStateOf(state: {
  canEdit: boolean;
  sync: BuilderSync;
  example: boolean;
  dirty: boolean;
  saveError: string | null;
}): SaveState {
  if (!state.canEdit) return { kind: "viewOnly" };
  if (state.sync !== "idle") return { kind: state.sync };
  if (!state.dirty) return { kind: state.example ? "example" : "saved" };
  if (state.saveError) return { kind: "failed", reason: state.saveError };
  return { kind: "unsaved" };
}

/** A builder test run: the files chosen per document (kept across runs) and the last run. */
export type TestSession = { files: Record<string, File>; runId: string | null };

/**
 * The workflow being edited and what the builder does with it: save, autosave, deploy.
 * "Unsaved" is derived, not stored: the draft deeply differs from the last saved draft, so an edit
 * and its undo is not a change, and edits made while a save is in flight stay unsaved.
 */
export function useBuilderWorkflow(
  workflow: Workflow,
  mode: "new" | "edit",
  core?: CoreEditorSession,
) {
  const t = useTranslations("workflows.builder");
  const tCommon = useTranslations("common");
  const tShared = useTranslations("shared");
  const legacyCanEdit = useCan("workflow:write");
  const canEdit = core?.canEdit ?? legacyCanEdit;
  const router = useRouter();
  const queryClient = useQueryClient();

  const [draft, setDraft] = useState<Draft>(() => ({
    name: workflow.name,
    documents: workflow.documents,
    rules: workflow.rules,
  }));
  // What the server has: the workflow as loaded, then each saved draft.
  const [saved, setSaved] = useState<Draft>(draft);
  const dirty = !dequal(draft, saved);

  const [step, setStep] = useState<BuilderStep>(0);
  const [persisted, setPersisted] = useState(mode === "edit");
  const [deployed, setDeployed] = useState(Boolean(core?.publishedVersion ?? workflow.deployedAt));
  const [id, setId] = useState(workflow.id);
  const [revision, setRevision] = useState(core?.revision ?? null);
  // The full key is returned once, by deploy; it is never stored (a reload shows the hint).
  const [apiKey, setApiKey] = useState(workflow.apiKey ?? "");
  const [testSession, setTestSession] = useState<TestSession>({ files: {}, runId: null });
  // Why the last save was refused (a rule half written, say), until a save goes through.
  const [saveError, setSaveError] = useState<string | null>(null);

  const saveMutation = $api.useMutation("put", "/v1/workflows/{workflow_id}");
  const deployMutation = $api.useMutation("post", "/v1/workflows/{workflow_id}/deploy");
  const copyMutation = $api.useMutation("post", "/v1/workflows/{workflow_id}/duplicate");
  const coreSave = useMutation({
    mutationFn: (snapshot: Draft) =>
      saveCoreWorkflow(id, revision, snapshot.name, {
        documents: snapshot.documents,
        rules: snapshot.rules,
        locale: core?.locale,
        timezone: core?.timezone,
      }),
  });
  const corePublish = useMutation({
    mutationFn: (saved: { id: string; revision: number }) =>
      publishCoreWorkflow(saved.id, saved.revision),
  });
  const sync: BuilderSync =
    deployMutation.isPending || corePublish.isPending
      ? "deploying"
      : saveMutation.isPending || copyMutation.isPending || coreSave.isPending
        ? "saving"
        : "idle";
  const saveState = saveStateOf({ canEdit, sync, example: workflow.readOnly, dirty, saveError });
  useUnsavedChangesWarning(dirty && canEdit);

  const update =
    <K extends keyof Draft>(key: K) =>
    (value: Draft[K]) =>
      setDraft((previous) => ({ ...previous, [key]: value }));

  /**
   * Save the draft; the first save of a new workflow moves the URL to its edit page. Autosave
   * and test runs leave out a rule still being written (it stays on screen); an explicit save
   * or a deploy sends every rule, so the server says what is missing.
   */
  const persist = async ({
    navigate,
    finishedRulesOnly = false,
  }: {
    navigate: boolean;
    finishedRulesOnly?: boolean;
  }): Promise<{ id: string; revision: number | null }> => {
    const snapshot = draft;
    if (!snapshot.name.trim()) throw new Error(t("toasts.nameRequired"));
    const rules = finishedRulesOnly
      ? snapshot.rules.filter((r) => r.conditions.length > 0 && r.conditions.every(isComplete))
      : snapshot.rules;
    const savedWorkflow = core ? await coreSave.mutateAsync({ ...snapshot, rules }) : null;
    if (!core) {
      await saveMutation.mutateAsync({
        params: { path: { workflow_id: workflow.id } },
        body: { ...snapshot, rules, description: workflow.description, owner: workflow.owner },
      });
      void queryClient.invalidateQueries({ queryKey: ["get", "/v1/workflows"] });
    }
    const savedId = savedWorkflow?.id ?? workflow.id;
    if (!persisted) {
      const href = `/workflows/${encodeURIComponent(savedId)}/edit${core ? "?owner=core" : ""}`;
      if (navigate) router.replace(href);
      else window.history.replaceState(null, "", href);
    }
    setId(savedId);
    setRevision(savedWorkflow?.revision ?? null);
    setSaved(snapshot);
    setSaveError(null);
    setPersisted(true);
    return { id: savedId, revision: savedWorkflow?.revision ?? null };
  };

  /** A shared workflow: the caller's own copy, with their edits, opened. */
  const saveAsCopy = async () => {
    const details = { description: workflow.description, owner: workflow.owner };
    const copy = await copyMutation.mutateAsync({
      params: { path: { workflow_id: workflow.id } },
      body: { name: tShared("copyName", { name: draft.name || workflow.name }), ...details },
    });
    await saveMutation.mutateAsync({
      params: { path: { workflow_id: copy.id } },
      body: { ...draft, name: copy.name, ...details },
    });
    void queryClient.invalidateQueries({ queryKey: ["get", "/v1/workflows"] });
    toast.success(tShared("copied"));
    router.replace(`/workflows/${copy.id}/edit`);
  };

  const handleSaveDraft = async ({ silent = false } = {}) => {
    if (!canEdit || sync !== "idle") return;
    if (workflow.readOnly && silent) return; // examples are copied on an explicit save
    try {
      if (workflow.readOnly) {
        await saveAsCopy();
        return;
      }
      await persist({ navigate: !silent, finishedRulesOnly: silent });
      if (!silent) {
        toast.success(t("toasts.draftSaved"), { description: t("toasts.draftSavedDetail") });
      }
    } catch (error) {
      const reason = errorMessage(error, tCommon("saveFailed"));
      setSaveError(reason);
      if (!silent) toast.error(reason);
    }
  };

  const handleDeploy = async () => {
    if (!canEdit || sync !== "idle") return;
    try {
      const canReuseDraft =
        core &&
        revision !== null &&
        !dirty &&
        draft.rules.every((rule) => rule.conditions.length && rule.conditions.every(isComplete));
      const saved = canReuseDraft ? { id, revision } : await persist({ navigate: false });
      if (core && saved.revision !== null) {
        const published = await corePublish.mutateAsync({ id: saved.id, revision: saved.revision });
        void queryClient.invalidateQueries({ queryKey: ["case-published-workflows"] });
        toast.success(t("core.published", { version: published.version }));
      } else {
        const result = await deployMutation.mutateAsync({
          params: { path: { workflow_id: saved.id } },
        });
        setApiKey(result.apiKey ?? "");
        toast.success(t("toasts.deployed"), { description: t("toasts.deployedDetail") });
      }
      setDeployed(true);
      setStep(2);
    } catch (error) {
      toast.error(errorMessage(error, tCommon("saveFailed")));
    }
  };

  // Autosave a saved workflow shortly after the last edit, when nothing else is in flight.
  const autosave = useEffectEvent(() => void handleSaveDraft({ silent: true }));
  useEffect(() => {
    if (!canEdit || !persisted || !dirty || sync !== "idle" || workflow.readOnly) return;
    const timer = window.setTimeout(autosave, AUTOSAVE_MS);
    return () => window.clearTimeout(timer);
  }, [canEdit, persisted, dirty, sync, draft, workflow.readOnly]);

  return {
    step,
    setStep,
    ...draft,
    setName: update("name"),
    setDocuments: update("documents"),
    setRules: update("rules"),
    canEdit,
    deployed,
    apiKey,
    sync,
    saveState,
    testSession,
    setTestSession,
    handleDeploy,
    handleSaveDraft,
    /** Save before a test run, so it uses what the builder shows (returns the workflow id). */
    saveForTestRun: async () => (await persist({ navigate: false, finishedRulesOnly: true })).id,
  };
}
