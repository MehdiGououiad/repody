"use client";

import { useQuery } from "@tanstack/react-query";
import { toast } from "@ui-sdk/react/toast";
import { ArrowRight, ChevronDown, Plus, Trash2 } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useTranslations } from "next-intl";
import { useMemo, useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible";
import {
  Drawer,
  DrawerBody,
  DrawerClose,
  DrawerContent,
  DrawerFooter,
  DrawerHeader,
} from "@/components/ui/drawer";
import { Field, FieldDescription, FieldError, FieldLabel } from "@/components/ui/field";
import {
  FileInput,
  FileInputItem,
  FileInputItemRemove,
  FileInputList,
  FileInputTrigger,
} from "@/components/ui/file-input";
import { Input, Textarea } from "@/components/ui/input";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { UPLOAD_ACCEPT } from "@/lib/uploads";
import { cn, shortId } from "@/lib/utils";
import { useHasModule } from "@/modules/core/entitlement-context";
import type { LaunchPipelineRequest } from "@/lib/api/generated/core/model";
import { launchPipeline } from "@/lib/api/generated/core/pipelines/pipelines";
import { getGetWorkflowVersionQueryOptions } from "@/lib/api/generated/core/workflows/workflows";
import { createCaseWithFiles, fetchPublishedWorkflows } from "./api";
import { parseOverrideValue } from "./helpers";
import { useErrorMessage } from "@/lib/hooks/use-error-message";

type CaseUpload = { id: string; file: File; templateId: string | null };

const PENDING_LAUNCH = "repody.pendingPipelineLaunch";

type KeyValueRow = {
  id: string;
  key: string;
  value: string;
};

const FORBIDDEN_PATH_SEGMENTS = new Set(["__proto__", "constructor", "prototype"]);

function setNestedKey(target: Record<string, unknown>, dotPath: string, value: unknown): void {
  const parts = dotPath
    .split(".")
    .map((p) => p.trim())
    .filter(Boolean);
  if (parts.length === 0 || parts.some((part) => FORBIDDEN_PATH_SEGMENTS.has(part))) return;
  let cursor = target;
  for (let i = 0; i < parts.length - 1; i++) {
    const part = parts[i];
    const existing = Object.hasOwn(cursor, part) ? cursor[part] : undefined;
    if (typeof existing !== "object" || existing === null || Array.isArray(existing)) {
      cursor[part] = {};
    }
    cursor = cursor[part] as Record<string, unknown>;
  }
  cursor[parts[parts.length - 1]] = value;
}

function buildPayloadFromRows(rows: KeyValueRow[]): Record<string, unknown> {
  const payload: Record<string, unknown> = {};
  for (const row of rows) {
    const key = row.key.trim();
    if (!key) continue;
    setNestedKey(payload, key, parseOverrideValue(row.value));
  }
  return payload;
}

function initialRowsForContext(
  fraudAnalysisId: string | null,
  auditId: string | null,
): KeyValueRow[] {
  const rows: KeyValueRow[] = [];
  if (fraudAnalysisId) {
    rows.push({ id: "prefill-fraud", key: "fraudAnalysisId", value: fraudAnalysisId });
  }
  if (auditId) {
    rows.push({ id: "prefill-audit", key: "auditId", value: auditId });
  }
  if (rows.length === 0) {
    // Blank: the placeholders show an example; a pre-filled value would go into real cases.
    rows.push({ id: "first-field", key: "", value: "" });
  }
  return rows;
}

export function NewPipelineDrawer({
  open,
  onOpenChange,
  initialRef,
  fraudAnalysisId,
  auditId,
  onCreated,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  initialRef?: string | null;
  fraudAnalysisId?: string | null;
  auditId?: string | null;
  onCreated?: () => void;
}) {
  const router = useRouter();
  const t = useTranslations("cases");
  const tCommon = useTranslations("common");
  const errorMessage = useErrorMessage();
  const hasIdp = useHasModule("idp");
  const hasFraud = useHasModule("fraud");

  const [externalRef, setExternalRef] = useState(initialRef ?? "");
  const [uploads, setUploads] = useState<CaseUpload[]>([]);
  const files = useMemo(() => uploads.map(({ file }) => file), [uploads]);
  const [fileError, setFileError] = useState<string | null>(null);
  const [rows, setRows] = useState<KeyValueRow[]>(() =>
    initialRowsForContext(fraudAnalysisId ?? null, auditId ?? null),
  );
  const [jsonOpen, setJsonOpen] = useState(false);
  const [rawJson, setRawJson] = useState("");
  const [jsonDirty, setJsonDirty] = useState(false);
  const [jsonError, setJsonError] = useState<string | null>(null);

  const [workflowKey, setWorkflowKey] = useState<string | null>(null);
  const [enableFraudPre, setEnableFraudPre] = useState(hasFraud && !fraudAnalysisId && !auditId);
  const [enableIdp, setEnableIdp] = useState(hasIdp && !fraudAnalysisId && !auditId);
  const [enableFraudPost, setEnableFraudPost] = useState(hasFraud && !fraudAnalysisId && !auditId);
  const [enableFourEyes, setEnableFourEyes] = useState(true);
  const [busy, setBusy] = useState(false);
  const submitting = useRef(false);
  const [pendingKey, setPendingKey] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const needsWorkflow = hasIdp && enableIdp;
  const publishedQuery = useQuery({
    queryKey: ["case-published-workflows"],
    queryFn: ({ signal }) => fetchPublishedWorkflows(signal),
    enabled: open && needsWorkflow,
  });
  const workflows = publishedQuery.data ?? [];
  const chosen = workflows.find((workflow) => workflow.key === workflowKey);
  const publishedVersion = chosen?.version ?? null;
  const chosenId = chosen?.id;
  const versionQuery = useQuery({
    ...getGetWorkflowVersionQueryOptions(chosenId ?? "", publishedVersion ?? 0),
    enabled: open && needsWorkflow && Boolean(chosenId) && publishedVersion !== null,
  });
  const templates = versionQuery.data?.definition.documents ?? [];
  const templateIds = new Set(templates.map((template) => template.id));
  const assignments = uploads.map(({ templateId }) =>
    templateId && templateIds.has(templateId)
      ? templateId
      : templates.length === 1
        ? templates[0].id
        : null,
  );

  const structuredPayload = useMemo(() => buildPayloadFromRows(rows), [rows]);
  const displayJson = jsonDirty ? rawJson : JSON.stringify(structuredPayload, null, 2);

  const stageSteps = useMemo(
    () => [
      {
        id: "fraud-pre",
        index: 1,
        label: t("stageFraudPre"),
        enabled: hasFraud && enableFraudPre,
        licensed: hasFraud,
        toggle: (v: boolean) => setEnableFraudPre(v),
      },
      {
        id: "idp",
        index: 2,
        label: t("stageIdp"),
        enabled: hasIdp && enableIdp,
        licensed: hasIdp,
        toggle: (v: boolean) => setEnableIdp(v),
      },
      {
        id: "fraud-post",
        index: 3,
        label: t("stageFraudPost"),
        enabled: hasFraud && enableFraudPost,
        licensed: hasFraud,
        toggle: (v: boolean) => setEnableFraudPost(v),
      },
      {
        id: "four-eyes",
        index: 4,
        label: t("stageFourEyes"),
        enabled: enableFourEyes,
        licensed: true,
        toggle: (v: boolean) => setEnableFourEyes(v),
      },
    ],
    [t, hasFraud, hasIdp, enableFraudPre, enableIdp, enableFraudPost, enableFourEyes],
  );

  const activeStages = stageSteps.filter((step) => step.enabled);
  const submitLabel = pendingKey ? t("retryLaunch") : t("launchCase");

  function workflowHint() {
    if (publishedQuery.isError || (chosen && versionQuery.isError)) {
      return t("workflowsOfflineHint");
    }
    if (publishedQuery.isPending || (chosen && versionQuery.isPending)) {
      return t("loadingWorkflows");
    }
    if (workflowKey && !chosen) return t("workflowChanged");
    if (workflows.length) return t("idpWorkflowHint");
    return (
      <span className="flex items-center gap-1.5">
        <span>{t("noWorkflowsHint")}</span>
        <Link
          href="/workflows/new"
          className="font-medium text-accent-ink underline-offset-2 hover:underline"
        >
          {t("createWorkflowLink")}
        </Link>
      </span>
    );
  }

  function handleJsonChange(next: string) {
    setRawJson(next);
    setJsonDirty(true);
    if (!next.trim()) {
      setJsonError(null);
      return;
    }
    try {
      const parsed = JSON.parse(next) as unknown;
      if (typeof parsed !== "object" || parsed === null || Array.isArray(parsed)) {
        setJsonError(t("payloadJsonObjectError"));
      } else {
        setJsonError(null);
      }
    } catch {
      setJsonError(t("payloadJsonInvalid"));
    }
  }

  function handleAddRow() {
    setRows((prev) => [...prev, { id: shortId(), key: "", value: "" }]);
    setJsonDirty(false);
  }

  function handleUpdateRow(id: string, patch: Partial<Omit<KeyValueRow, "id">>) {
    setRows((prev) => prev.map((row) => (row.id === id ? { ...row, ...patch } : row)));
    setJsonDirty(false);
  }

  function handleRemoveRow(id: string) {
    setRows((prev) => prev.filter((row) => row.id !== id));
    setJsonDirty(false);
  }

  async function handleSubmit(event: React.FormEvent) {
    event.preventDefault();
    if (submitting.current) return;
    setError(null);
    if ((needsWorkflow || (hasFraud && (enableFraudPre || enableFraudPost))) && !files.length) {
      setFileError(t("sourceDocumentsRequired"));
      return;
    }
    if (files.reduce((total, file) => total + file.size, 0) > 25 * 1024 * 1024) {
      setFileError(t("sourceDocumentsLimit"));
      return;
    }

    if (
      needsWorkflow &&
      (!chosen ||
        versionQuery.isError ||
        versionQuery.data?.workflow_id !== chosen.id ||
        versionQuery.data.version !== chosen.version)
    ) {
      setError(t(!chosen && workflowKey ? "workflowChanged" : "idpWorkflowRequired"));
      return;
    }
    const assigned = assignments.filter((id) => id !== null);
    if (
      needsWorkflow &&
      (assigned.length !== files.length || new Set(assigned).size !== templateIds.size)
    ) {
      setError(t("workflowAssignmentsRequired"));
      return;
    }

    let parsedPayload: Record<string, unknown> = structuredPayload;
    if (jsonDirty && rawJson.trim()) {
      try {
        const parsed = JSON.parse(rawJson) as unknown;
        if (typeof parsed !== "object" || parsed === null || Array.isArray(parsed)) {
          setJsonError(t("payloadJsonObjectError"));
          return;
        }
        parsedPayload = parsed as Record<string, unknown>;
      } catch {
        setJsonError(t("payloadJsonInvalid"));
        return;
      }
    }

    submitting.current = true;
    setBusy(true);
    try {
      if (needsWorkflow) {
        const latest = await publishedQuery.refetch();
        if (!latest.isSuccess) {
          setError(t("workflowsOfflineHint"));
          return;
        }
        if (!latest.data.some((workflow) => workflow.key === workflowKey)) {
          setWorkflowKey(null);
          setError(t("workflowChanged"));
          return;
        }
      }
      const metadata = { external_ref: externalRef.trim() || null, input_payload: parsedPayload };
      const stages: LaunchPipelineRequest["stages"] = [];
      if (hasFraud && enableFraudPre) {
        stages.push({
          kind: "fraud_pre_check",
          document_type: "generic",
        });
      }
      if (needsWorkflow && chosen) {
        stages.push({
          kind: "idp_workflow",
          workflow_id: chosen.id,
          workflow_version: chosen.version,
          template_ids: assigned,
        });
      }
      if (hasFraud && enableFraudPost) {
        stages.push({ kind: "fraud_post_verify", document_type: "generic" });
      }

      if (enableFourEyes) {
        stages.push({ kind: "four_eyes_gate" });
      }

      let caseId: string;
      const query = new URLSearchParams();
      const saved = sessionStorage.getItem(PENDING_LAUNCH);
      if (saved && saved !== pendingKey) {
        setPendingKey(saved);
        return;
      }
      if (stages.length) {
        const key = saved ?? pendingKey ?? crypto.randomUUID();
        sessionStorage.setItem(PENDING_LAUNCH, key);
        setPendingKey(key);
        const run = await launchPipeline(
          { launch: JSON.stringify({ ...metadata, stages }), files },
          { headers: { "Idempotency-Key": key } },
        );
        sessionStorage.removeItem(PENDING_LAUNCH);
        setPendingKey(null);
        caseId = run.case_id;
        query.set("pipelineId", run.id);
      } else {
        caseId = (await createCaseWithFiles(metadata, files)).id;
      }

      toast.success(t("pipelineCreated"), {
        description: metadata.external_ref || caseId,
      });
      onOpenChange(false);
      setWorkflowKey(null);
      setUploads([]);
      setFileError(null);
      onCreated?.();
      const path = `/cases/${encodeURIComponent(caseId)}`;
      router.push(query.size ? `${path}?${query.toString()}` : path);
    } catch (err) {
      setError(errorMessage(err, t("createFailed")));
    } finally {
      submitting.current = false;
      setBusy(false);
    }
  }

  return (
    <Drawer open={open} onOpenChange={onOpenChange} side="right">
      <DrawerContent size="md">
        <DrawerHeader title={t("newPipeline")} description={t("drawerDescription")} />
        <form onSubmit={handleSubmit} className="flex min-h-0 flex-1 flex-col">
          <DrawerBody className="flex flex-col gap-5">
            <Field name="external_ref">
              <FieldLabel>{t("externalRefLabel")}</FieldLabel>
              <Input
                value={externalRef}
                onChange={(e) => setExternalRef(e.target.value)}
                placeholder="CASE-2026-001"
                autoComplete="off"
              />
              <FieldDescription>{t("externalRefHint")}</FieldDescription>
            </Field>

            <Field name="case_documents" invalid={fileError ? true : undefined}>
              <FieldLabel>{t("sourceDocuments")}</FieldLabel>
              <FileInput
                multiple
                accept={UPLOAD_ACCEPT}
                value={files}
                disabled={busy}
                onValueChange={(next) => {
                  const previous = new Map(uploads.map((upload) => [upload.file, upload]));
                  setUploads(
                    next.map(
                      (file) => previous.get(file) ?? { id: shortId(), file, templateId: null },
                    ),
                  );
                  setFileError(null);
                }}
                onReject={() => setFileError(t("sourceDocumentsInvalid"))}
              >
                <FileInputTrigger variant="secondary">{t("chooseDocuments")}</FileInputTrigger>
                <FileInputList aria-label={t("sourceDocuments")}>
                  <FileInputItem>
                    {({ file }) => (
                      <>
                        <span className="min-w-0 flex-1 truncate">{file.name}</span>
                        <FileInputItemRemove
                          aria-label={t("removeDocument", { name: file.name })}
                        />
                      </>
                    )}
                  </FileInputItem>
                </FileInputList>
              </FileInput>
              {fileError ? <FieldError match>{fileError}</FieldError> : null}
            </Field>

            <section className="flex flex-col gap-3 rounded-lg border border-line bg-panel p-3.5">
              <div className="flex items-center justify-between gap-2">
                <h3 className="eyebrow text-ink-2">{t("stagesLegend")}</h3>
                <span className="text-xs tabular-nums text-ink-3">
                  {t("activeStagesCount", { count: activeStages.length })}
                </span>
              </div>

              <ol
                aria-label={t("pipelineFlowLabel")}
                className="flex flex-wrap items-center gap-1.5 rounded-md border border-line bg-canvas px-2.5 py-2"
              >
                {activeStages.length > 0 ? (
                  activeStages.map((step, idx) => (
                    <li key={step.id} className="flex items-center gap-1.5">
                      <span className="inline-flex items-center gap-1.5 rounded-md border border-line-strong bg-panel px-2 py-0.5 text-xs font-medium text-ink">
                        <span className="font-mono text-2xs tabular-nums text-accent-ink">
                          {step.index}
                        </span>
                        <span>{step.label}</span>
                      </span>
                      {idx < activeStages.length - 1 ? (
                        <ArrowRight className="size-3 shrink-0 text-ink-3" aria-hidden />
                      ) : null}
                    </li>
                  ))
                ) : (
                  <li className="text-xs text-ink-3">{t("noStagesSelected")}</li>
                )}
              </ol>

              <div className="grid gap-2 sm:grid-cols-2">
                {stageSteps.map((step) => (
                  <label
                    key={step.id}
                    htmlFor={`stage-toggle-${step.id}`}
                    className={cn(
                      "flex cursor-pointer items-center justify-between gap-2 rounded-md border border-line px-2.5 py-2 text-xs transition-colors",
                      step.licensed ? "hover:bg-hover" : "cursor-not-allowed opacity-55",
                      step.enabled && "border-accent/40 bg-accent-wash/40",
                    )}
                  >
                    <span className="flex min-w-0 items-center gap-2">
                      <Checkbox
                        id={`stage-toggle-${step.id}`}
                        checked={step.enabled}
                        disabled={!step.licensed || busy}
                        onCheckedChange={(v) => step.toggle(Boolean(v))}
                      />
                      <span className="truncate font-medium text-ink">
                        {step.index}. {step.label}
                      </span>
                    </span>
                    {!step.licensed ? (
                      <span className="shrink-0 text-2xs text-ink-3">{t("moduleUnlicensed")}</span>
                    ) : null}
                  </label>
                ))}
              </div>
            </section>

            {needsWorkflow ? (
              <div className="flex flex-col gap-3">
                <Field name="workflow_id">
                  <FieldLabel>{t("idpWorkflowLabel")}</FieldLabel>
                  <Select
                    value={chosen?.key ?? null}
                    disabled={busy || workflows.length === 0}
                    onValueChange={(next) => {
                      setWorkflowKey(next);
                      setUploads((current) =>
                        current.map((upload) => ({ ...upload, templateId: null })),
                      );
                      setError(null);
                    }}
                  >
                    <SelectTrigger className="h-8 w-full">
                      <SelectValue placeholder={t("selectWorkflowPlaceholder")} />
                    </SelectTrigger>
                    <SelectContent>
                      {workflows.map((workflow) => (
                        <SelectItem key={workflow.key} value={workflow.key}>
                          <span className="truncate">
                            {workflow.name} · v{workflow.version}
                          </span>
                        </SelectItem>
                      ))}
                    </SelectContent>
                  </Select>
                  <FieldDescription>{workflowHint()}</FieldDescription>
                </Field>
                {templates.length
                  ? uploads.map(({ id, file }, index) => (
                      <Field key={id} name={`template-${id}`}>
                        <FieldLabel>
                          {t("workflowTemplateForFile", { number: index + 1, name: file.name })}
                        </FieldLabel>
                        <Select
                          value={assignments[index]}
                          disabled={busy}
                          onValueChange={(templateId) => {
                            setUploads((current) =>
                              current.map((upload) =>
                                upload.id === id ? { ...upload, templateId } : upload,
                              ),
                            );
                            setError(null);
                          }}
                        >
                          <SelectTrigger className="h-8 w-full">
                            <SelectValue placeholder={t("workflowTemplatePlaceholder")} />
                          </SelectTrigger>
                          <SelectContent>
                            {templates.map((template) => (
                              <SelectItem key={template.id} value={template.id}>
                                {template.documentType || template.id}
                              </SelectItem>
                            ))}
                          </SelectContent>
                        </Select>
                      </Field>
                    ))
                  : null}
              </div>
            ) : null}

            <section className="flex flex-col gap-2.5">
              <div className="flex items-center justify-between gap-2">
                <div>
                  <h3 className="eyebrow text-ink-2">{t("initialFieldsTitle")}</h3>
                  <p className="text-xs text-ink-3">{t("initialFieldsHint")}</p>
                </div>
                <Button
                  type="button"
                  variant="ghost"
                  size="xs"
                  onClick={handleAddRow}
                  disabled={busy}
                >
                  <Plus className="size-3" aria-hidden />
                  <span>{t("addField")}</span>
                </Button>
              </div>

              {rows.length > 0 ? (
                <div className="flex flex-col gap-2">
                  {rows.map((row) => (
                    <div key={row.id} className="grid grid-cols-[1fr_1fr_auto] items-center gap-2">
                      <Input
                        compact
                        aria-label={t("overrideField")}
                        value={row.key}
                        onChange={(e) => handleUpdateRow(row.id, { key: e.target.value })}
                        placeholder="invoice.total"
                        className="font-mono text-xs"
                        disabled={busy}
                      />
                      <Input
                        compact
                        aria-label={t("fieldValueLabel")}
                        value={row.value}
                        onChange={(e) => handleUpdateRow(row.id, { value: e.target.value })}
                        placeholder="1000.00"
                        className="font-mono text-xs"
                        disabled={busy}
                      />
                      <Button
                        type="button"
                        variant="ghost"
                        size="icon-xs"
                        aria-label={t("removeField")}
                        onClick={() => handleRemoveRow(row.id)}
                        disabled={busy}
                      >
                        <Trash2 className="size-3.5 text-ink-3" aria-hidden />
                      </Button>
                    </div>
                  ))}
                </div>
              ) : (
                <p className="rounded-md border border-dashed border-line px-3 py-2 text-xs text-ink-3">
                  {t("emptyFieldsHint")}
                </p>
              )}

              <Collapsible open={jsonOpen} onOpenChange={setJsonOpen} className="pt-1">
                <CollapsibleTrigger className="text-xs text-ink-3 hover:text-ink">
                  <ChevronDown
                    className={cn(
                      "size-3.5 transition-transform duration-150",
                      jsonOpen && "rotate-180",
                    )}
                    aria-hidden
                  />
                  <span>{t("advancedJsonToggle")}</span>
                </CollapsibleTrigger>
                <CollapsibleContent className="pt-2">
                  <Field name="payload_json" invalid={jsonError ? true : undefined}>
                    <FieldLabel>{t("payloadLabel")}</FieldLabel>
                    <Textarea
                      value={displayJson}
                      onChange={(e) => handleJsonChange(e.target.value)}
                      className="min-h-28 font-mono text-xs"
                      disabled={busy}
                    />
                    {jsonError ? <FieldError match>{jsonError}</FieldError> : null}
                  </Field>
                </CollapsibleContent>
              </Collapsible>
            </section>

            {pendingKey && !busy ? (
              <div className="flex flex-col items-start gap-2 text-sm">
                <output>{t("pendingLaunch")}</output>
                <Button
                  type="button"
                  variant="secondary"
                  size="sm"
                  onClick={() => {
                    sessionStorage.removeItem(PENDING_LAUNCH);
                    setPendingKey(null);
                    setError(null);
                  }}
                >
                  {t("separateLaunch")}
                </Button>
              </div>
            ) : null}
            {error ? (
              <p
                role="alert"
                className="rounded-md border border-fail/40 bg-fail-wash px-3 py-2 text-xs text-fail-ink"
              >
                {error}
              </p>
            ) : null}
          </DrawerBody>

          <DrawerFooter>
            <DrawerClose render={<Button type="button" variant="ghost" size="sm" />}>
              {tCommon("cancel")}
            </DrawerClose>
            <Button
              type="submit"
              variant="primary"
              size="sm"
              disabled={busy || Boolean(jsonError) || (Boolean(pendingKey) && !activeStages.length)}
            >
              <span>{busy ? t("launching") : submitLabel}</span>
              <ArrowRight className="size-3.5" aria-hidden />
            </Button>
          </DrawerFooter>
        </form>
      </DrawerContent>
    </Drawer>
  );
}
