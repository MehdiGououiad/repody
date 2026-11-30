"use client";

import { toast } from "@ui-sdk/react/toast";
import { ArrowRight, ChevronDown, Plus, Trash2 } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useTranslations } from "next-intl";
import { useEffect, useMemo, useState } from "react";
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
import { StatusGlyph } from "@/components/ui/status-glyph";
import { UPLOAD_ACCEPT } from "@/lib/uploads";
import { cn, shortId } from "@/lib/utils";
import { useHasModule } from "@/modules/core/entitlement-context";
import { createApproval, createCase, fetchIdpWorkflows, startPipeline } from "./api";
import { parseOverrideValue } from "./helpers";
import type { IdpWorkflowOption, PipelineStageInput } from "./types";

type KeyValueRow = {
  id: string;
  key: string;
  value: string;
};

function setNestedKey(target: Record<string, unknown>, dotPath: string, value: unknown): void {
  const parts = dotPath
    .split(".")
    .map((p) => p.trim())
    .filter(Boolean);
  if (parts.length === 0) return;
  let cursor = target;
  for (let i = 0; i < parts.length - 1; i++) {
    const part = parts[i];
    const existing = cursor[part];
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
    rows.push({ id: "default-total", key: "invoice.total", value: "1000.00" });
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
  const hasIdp = useHasModule("idp");
  const hasFraud = useHasModule("fraud");

  const [externalRef, setExternalRef] = useState(initialRef ?? "");
  const [files, setFiles] = useState<File[]>([]);
  const [fileError, setFileError] = useState<string | null>(null);
  const [rows, setRows] = useState<KeyValueRow[]>(() =>
    initialRowsForContext(fraudAnalysisId ?? null, auditId ?? null),
  );
  const [jsonOpen, setJsonOpen] = useState(false);
  const [rawJson, setRawJson] = useState("");
  const [jsonDirty, setJsonDirty] = useState(false);
  const [jsonError, setJsonError] = useState<string | null>(null);

  const [workflows, setWorkflows] = useState<IdpWorkflowOption[] | null>(null);
  const [workflowsOffline, setWorkflowsOffline] = useState(false);
  const [workflowId, setWorkflowId] = useState("");
  const [enableFraudPre, setEnableFraudPre] = useState(hasFraud && !fraudAnalysisId && !auditId);
  const [enableIdp, setEnableIdp] = useState(hasIdp && !fraudAnalysisId && !auditId);
  const [enableFraudPost, setEnableFraudPost] = useState(hasFraud && !fraudAnalysisId && !auditId);
  const [enableFourEyes, setEnableFourEyes] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const contextKey = `${initialRef ?? ""}|${fraudAnalysisId ?? ""}|${auditId ?? ""}`;
  const [prevContextKey, setPrevContextKey] = useState(contextKey);
  if (contextKey !== prevContextKey) {
    setPrevContextKey(contextKey);
    if (initialRef) setExternalRef(initialRef);
    if (fraudAnalysisId || auditId) {
      setRows(initialRowsForContext(fraudAnalysisId ?? null, auditId ?? null));
      setJsonDirty(false);
      setRawJson("");
      setEnableFraudPre(false);
      setEnableIdp(false);
      setEnableFraudPost(false);
    }
  }

  useEffect(() => {
    if (!open || !hasIdp || workflows !== null) return;
    let cancelled = false;
    fetchIdpWorkflows()
      .then((list) => {
        if (cancelled) return;
        setWorkflows(list);
        setWorkflowsOffline(false);
        setWorkflowId((prev) => {
          if (prev) return prev;
          const active = list.find((w) => w.status === "active") ?? list[0];
          return active?.id ?? "";
        });
      })
      .catch(() => {
        if (cancelled) return;
        setWorkflows([]);
        setWorkflowsOffline(true);
      });
    return () => {
      cancelled = true;
    };
  }, [open, hasIdp, workflows]);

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
    setError(null);
    if (((hasFraud && enableFraudPre) || (hasIdp && enableIdp)) && files.length === 0) {
      setFileError(t("sourceDocumentsRequired"));
      return;
    }
    if (files.reduce((total, file) => total + file.size, 0) > 25 * 1024 * 1024) {
      setFileError(t("sourceDocumentsLimit"));
      return;
    }

    if (hasIdp && enableIdp && !workflowId.trim()) {
      setError(t("idpWorkflowRequired"));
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

    setBusy(true);
    try {
      const createdCase = await createCase(
        { external_ref: externalRef.trim() || null, input_payload: parsedPayload },
        files,
      );

      const stages: PipelineStageInput[] = [];
      if (hasFraud && enableFraudPre) stages.push({ kind: "fraud_pre_check" });
      if (hasIdp && enableIdp) stages.push({ kind: "idp", workflow_id: workflowId.trim() });
      if (hasFraud && enableFraudPost) stages.push({ kind: "fraud_post_verify" });

      let approvalId: string | undefined;
      const automated = stages.length > 0;
      if (enableFourEyes && !automated) {
        const apr = await createApproval({
          case_id: createdCase.id,
          stage_name: "four_eyes_gate",
          payload_snapshot: parsedPayload,
        });
        approvalId = apr.id;
      }

      if (enableFourEyes) stages.push({ kind: "four_eyes_gate", approval_id: approvalId });

      const run = stages.length > 0 ? await startPipeline(createdCase.id, stages) : null;

      toast.success(t("pipelineCreated"), {
        description: createdCase.external_ref || createdCase.id,
      });
      onOpenChange(false);
      setFiles([]);
      setFileError(null);
      onCreated?.();
      const query = new URLSearchParams();
      if (approvalId) query.set("approvalId", approvalId);
      if (automated && run) query.set("pipelineId", run.id);
      const path = `/cases/${encodeURIComponent(createdCase.id)}`;
      router.push(query.size ? `${path}?${query.toString()}` : path);
    } catch (err) {
      setError(err instanceof Error ? err.message : t("createFailed"));
    } finally {
      setBusy(false);
    }
  }

  const hasWorkflowList = Array.isArray(workflows) && workflows.length > 0;

  return (
    <Drawer open={open} onOpenChange={onOpenChange} side="right">
      <DrawerContent size="md">
        <DrawerHeader title={t("drawerTitle")} description={t("drawerDescription")} />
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

            <Field name="case_documents" invalid={Boolean(fileError)}>
              <FieldLabel>{t("sourceDocuments")}</FieldLabel>
              <FileInput
                multiple
                accept={UPLOAD_ACCEPT}
                value={files}
                disabled={busy}
                onValueChange={(next) => {
                  setFiles(next);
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

            {hasIdp && enableIdp ? (
              <Field name="workflow_id">
                <FieldLabel>{t("idpWorkflowLabel")}</FieldLabel>
                {hasWorkflowList ? (
                  <Select
                    value={workflowId || null}
                    onValueChange={(next) => setWorkflowId(next ?? "")}
                  >
                    <SelectTrigger className="h-8 w-full" aria-label={t("idpWorkflowLabel")}>
                      <SelectValue placeholder={t("selectWorkflowPlaceholder")} />
                    </SelectTrigger>
                    <SelectContent>
                      {workflows.map((wf) => (
                        <SelectItem key={wf.id} value={wf.id}>
                          <StatusGlyph status={wf.status === "active" ? "live" : "draft"} />
                          <span className="truncate">{wf.name}</span>
                        </SelectItem>
                      ))}
                    </SelectContent>
                  </Select>
                ) : (
                  <Input
                    value={workflowId}
                    onChange={(e) => setWorkflowId(e.target.value)}
                    placeholder="wf-invoices"
                    autoComplete="off"
                  />
                )}
                <FieldDescription>
                  {workflowsOffline ? (
                    t("workflowsOfflineHint")
                  ) : workflows && workflows.length === 0 ? (
                    <span className="flex items-center gap-1.5">
                      <span>{t("noWorkflowsHint")}</span>
                      <Link
                        href="/workflows/new"
                        className="font-medium text-accent-ink underline-offset-2 hover:underline"
                      >
                        {t("createWorkflowLink")}
                      </Link>
                    </span>
                  ) : (
                    t("idpWorkflowHint")
                  )}
                </FieldDescription>
              </Field>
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
            <Button type="submit" variant="primary" size="sm" disabled={busy || Boolean(jsonError)}>
              <span>{busy ? t("launching") : t("launchCase")}</span>
              <ArrowRight className="size-3.5" aria-hidden />
            </Button>
          </DrawerFooter>
        </form>
      </DrawerContent>
    </Drawer>
  );
}
