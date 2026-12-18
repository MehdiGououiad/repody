"use client";

import { toast } from "@ui-sdk/react/toast";
import { useQuery } from "@tanstack/react-query";
import { ArrowRight, ChevronDown, FileUp, Plus, Trash2 } from "lucide-react";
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
  FileInputDropzone,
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
import { AcceptedLaunchNotice, LaunchRecovery, useLaunchIntent } from "./launch-intent";
import { getGetWorkflowVersionQueryOptions } from "@/lib/api/generated/core/workflows/workflows";
import { launchPipeline } from "@/lib/api/generated/core/pipelines/pipelines";
import { isTransientApiError } from "@/lib/api/api-error";
import { fetchPublishedWorkflows } from "./api";
import { launchEach } from "./launch-each";
import { parseOverrideValue } from "./helpers";
import { useErrorMessage } from "@/lib/hooks/use-error-message";

type CaseUpload = {
  id: string;
  file: File;
  templateId: string | null;
  /** Names the launch of this file alone, so sending it again cannot start it twice. */
  launchKey: string;
  /** Why this file's own case was not started. */
  problem?: string;
};

const MAX_REQUEST_BYTES = 25 * 1024 * 1024;

function newUpload(file: File): CaseUpload {
  return { id: shortId(), file, templateId: null, launchKey: crypto.randomUUID() };
}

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
  const problems = new Map(
    uploads.flatMap(({ file, problem }) => (problem ? [[file, problem] as const] : [])),
  );
  const [fileError, setFileError] = useState<string | null>(null);
  const [rows, setRows] = useState<KeyValueRow[]>(() =>
    initialRowsForContext(fraudAnalysisId ?? null, auditId ?? null),
  );
  // Opened on its own when the case details come from another screen, or no workflow reads files.
  const [optionsOpen, setOptionsOpen] = useState(!hasIdp || Boolean(fraudAnalysisId || auditId));
  const [jsonOpen, setJsonOpen] = useState(false);
  const [rawJson, setRawJson] = useState("");
  const [jsonDirty, setJsonDirty] = useState(false);
  const [jsonError, setJsonError] = useState<string | null>(null);

  const [workflowKey, setWorkflowKey] = useState<string | null>(null);
  const [enableFraudPre, setEnableFraudPre] = useState(hasFraud && !fraudAnalysisId && !auditId);
  const [enableIdp, setEnableIdp] = useState(hasIdp && !fraudAnalysisId && !auditId);
  // Core asks for a person when a check raises something. Without any check, only this step does.
  const [enableFourEyes, setEnableFourEyes] = useState(!enableFraudPre && !enableIdp);
  const [separate, setSeparate] = useState(true);
  const [launched, setLaunched] = useState<number | null>(null);
  const [busy, setBusy] = useState(false);
  const submitting = useRef(false);
  const intent = useLaunchIntent();
  const [error, setError] = useState<string | null>(null);

  const needsWorkflow = hasIdp && enableIdp;
  const publishedQuery = useQuery({
    queryKey: ["case-published-workflows"],
    queryFn: ({ signal }) => fetchPublishedWorkflows(signal),
    enabled: open && needsWorkflow,
  });
  const workflows = publishedQuery.data ?? [];
  // With one workflow there is nothing to choose.
  const onlyWorkflow = workflowKey === null && workflows.length === 1 ? workflows[0] : undefined;
  const chosen = workflows.find((workflow) => workflow.key === workflowKey) ?? onlyWorkflow;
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

  // Only where one file is a whole case: a workflow that reads several documents needs them together.
  // The last file left of a pile goes on as its own case: it may have a launch to repeat.
  const ofPile = uploads.length > 1 || problems.size > 0;
  const canSeparate = needsWorkflow && templates.length === 1 && ofPile && !intent.pending;
  const oneCasePerFile = canSeparate && separate;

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
        id: "four-eyes",
        index: 3,
        label: t("stageFourEyes"),
        enabled: enableFourEyes,
        licensed: true,
        toggle: (v: boolean) => setEnableFourEyes(v),
      },
    ],
    [t, hasFraud, hasIdp, enableFraudPre, enableIdp, enableFourEyes],
  );

  const activeStages = stageSteps.filter((step) => step.enabled);
  const submitLabel = intent.pending
    ? t("retryLaunch")
    : oneCasePerFile
      ? t("launchCases", { count: uploads.length })
      : t("launchCase");
  const busyLabel =
    launched === null
      ? t("launching")
      : t("launchingEach", { done: launched, total: uploads.length });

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

  function reset() {
    setWorkflowKey(null);
    setUploads([]);
    setFileError(null);
    onCreated?.();
  }

  async function launchSeparately(request: LaunchPipelineRequest) {
    setLaunched(0);
    const failures = await launchEach(
      uploads,
      ({ file, launchKey }) =>
        launchPipeline(
          { launch: JSON.stringify(request), files: [file] },
          { headers: { "Idempotency-Key": launchKey } },
        ),
      setLaunched,
    );
    setLaunched(null);
    const started = uploads.length - failures.length;
    if (started) toast.success(t("casesStarted", { count: started }));
    if (!failures.length) {
      onOpenChange(false);
      reset();
      return;
    }
    if (started) onCreated?.();
    // What is left can be sent again. A launch that may have reached Core keeps its key.
    setUploads(
      failures.map(({ item, error: problem }) => ({
        ...item,
        launchKey: isTransientApiError(problem) ? item.launchKey : crypto.randomUUID(),
        problem: errorMessage(problem, t("createFailed")),
      })),
    );
    setFileError(t("filesNotStarted", { count: failures.length }));
  }

  async function handleSubmit(event: React.FormEvent) {
    event.preventDefault();
    if (submitting.current) return;
    setError(null);
    if ((needsWorkflow || (hasFraud && enableFraudPre)) && !files.length) {
      setFileError(t("sourceDocumentsRequired"));
      return;
    }
    const requestBytes = oneCasePerFile
      ? Math.max(...files.map((file) => file.size))
      : files.reduce((total, file) => total + file.size, 0);
    if (requestBytes > MAX_REQUEST_BYTES) {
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
        if (!latest.data.some((workflow) => workflow.key === chosen?.key)) {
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
          template_ids: oneCasePerFile ? assigned.slice(0, 1) : assigned,
        });
      }

      if (enableFourEyes) {
        stages.push({ kind: "four_eyes_gate" });
      }

      if (oneCasePerFile) {
        await launchSeparately({ ...metadata, stages });
        return;
      }

      let caseId: string;
      const query = new URLSearchParams();
      if (stages.length) {
        const run = await intent.submit({ ...metadata, stages }, files);
        if (!run) return;
        caseId = run.case_id;
        query.set("pipelineId", run.id);
      } else {
        const created = await intent.submitCase(metadata, files);
        if (!created) return;
        caseId = created.id;
      }

      onOpenChange(false);
      reset();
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
    <Drawer open={open} onOpenChange={onOpenChange} dismissible={!busy} side="right">
      <DrawerContent size="md">
        <DrawerHeader title={t("newPipeline")} description={t("drawerDescription")} />
        <form onSubmit={handleSubmit} className="flex min-h-0 flex-1 flex-col">
          <DrawerBody className="flex flex-col gap-5">
            <Field name="case_documents" invalid={fileError ? true : undefined}>
              <FieldLabel>{t("sourceDocuments")}</FieldLabel>
              <FileInput
                multiple
                accept={UPLOAD_ACCEPT}
                value={files}
                disabled={busy}
                onValueChange={(next) => {
                  const previous = new Map(uploads.map((upload) => [upload.file, upload]));
                  setUploads(next.map((file) => previous.get(file) ?? newUpload(file)));
                  setFileError(null);
                }}
                onReject={() => setFileError(t("sourceDocumentsInvalid"))}
              >
                <FileInputDropzone>
                  <FileUp className="size-5 text-ink-3" aria-hidden />
                  <p className="text-[13px] font-medium text-ink">{t("documentsDropHint")}</p>
                  <p className="text-xs text-ink-3">{t("documentsFormatsHint")}</p>
                  <FileInputTrigger variant="secondary" size="xs" className="mt-1">
                    {t("chooseDocuments")}
                  </FileInputTrigger>
                </FileInputDropzone>
                <FileInputList aria-label={t("sourceDocuments")}>
                  <FileInputItem>
                    {({ file }) => (
                      <>
                        <span className="flex min-w-0 flex-1 flex-col">
                          <span className="truncate">{file.name}</span>
                          {problems.has(file) ? (
                            <span className="text-xs text-fail-ink">{problems.get(file)}</span>
                          ) : null}
                        </span>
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
                {canSeparate ? (
                  <label
                    htmlFor="one-case-per-file"
                    className="flex cursor-pointer items-center gap-2 text-[13px] text-ink"
                  >
                    <Checkbox
                      id="one-case-per-file"
                      checked={separate}
                      disabled={busy}
                      onCheckedChange={(next) => setSeparate(Boolean(next))}
                    />
                    {t("oneCasePerFile")}
                  </label>
                ) : null}
                {templates.length > 1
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

            <section aria-label={t("stagesLegend")} className="flex flex-col gap-3">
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
              {enableFourEyes || activeStages.length === 0 ? null : (
                <p className="text-xs text-ink-2">{t("cleanCasesHint")}</p>
              )}
              <Collapsible open={optionsOpen} onOpenChange={setOptionsOpen}>
                <CollapsibleTrigger className="text-xs text-ink-2 hover:text-ink">
                  <ChevronDown
                    className={cn(
                      "size-3.5 transition-transform duration-150",
                      optionsOpen && "rotate-180",
                    )}
                    aria-hidden
                  />
                  <span>{t("launchOptions")}</span>
                </CollapsibleTrigger>
                <CollapsibleContent className="flex flex-col gap-5 pt-3">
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
                          <span className="shrink-0 text-2xs text-ink-3">
                            {t("moduleUnlicensed")}
                          </span>
                        ) : null}
                      </label>
                    ))}
                  </div>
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
                          <div
                            key={row.id}
                            className="grid grid-cols-[1fr_1fr_auto] items-center gap-2"
                          >
                            <Input
                              compact
                              aria-label={t("fieldNameLabel")}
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
                </CollapsibleContent>
              </Collapsible>
            </section>
          </DrawerBody>

          {/* Beside the button, not at the end of a long form: it answers the button. */}
          {intent.pending && !busy ? (
            <div className="mx-5 mb-3 shrink-0 rounded-md border border-warn/40 bg-warn-wash px-3 py-2">
              <LaunchRecovery
                onSeparate={() => {
                  intent.clear();
                  setError(null);
                }}
              />
            </div>
          ) : null}
          {!intent.pending && intent.acceptedPath && !busy ? (
            <div className="mx-5 mb-3 shrink-0">
              <AcceptedLaunchNotice href={intent.acceptedPath} onDismiss={intent.clearAccepted} />
            </div>
          ) : null}
          {error ? (
            <p
              role="alert"
              className="mx-5 mb-3 shrink-0 rounded-md border border-fail/40 bg-fail-wash px-3 py-2 text-xs text-fail-ink"
            >
              {error}
            </p>
          ) : null}

          <DrawerFooter>
            <DrawerClose
              render={<Button type="button" variant="ghost" size="sm" disabled={busy} />}
            >
              {tCommon("cancel")}
            </DrawerClose>
            <Button
              type="submit"
              variant="primary"
              size="sm"
              disabled={
                busy ||
                Boolean(jsonError) ||
                (intent.pending && intent.pendingStandalone !== (activeStages.length === 0))
              }
            >
              <span>{busy ? busyLabel : submitLabel}</span>
              <ArrowRight className="size-3.5" aria-hidden />
            </Button>
          </DrawerFooter>
        </form>
      </DrawerContent>
    </Drawer>
  );
}
