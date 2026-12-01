"use client";

import { formatFileSize } from "@ui-sdk/react/file-input";
import { toast } from "@ui-sdk/react/toast";
import { ChevronRight, FileText, FileUp, Loader2 } from "lucide-react";
import { useTranslations } from "next-intl";
import { useEffect, useRef, useState } from "react";
import { Button } from "@/components/ui/button";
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
import { Textarea } from "@/components/ui/input";
import { cn } from "@/lib/utils";
import { analyzeDocument, fetchAuditExtractedJson } from "./api";
import { validateExtractedJson } from "./helpers";
import type { FraudAnalysis } from "./types";

const ACCEPTED_TYPES = [
  "application/pdf",
  "image/png",
  "image/jpeg",
  "image/webp",
  ".pdf",
  ".png",
  ".jpg",
  ".jpeg",
  ".webp",
];

type NewScanDrawerProps = {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onSuccess: (analysis: FraudAnalysis) => void;
  fromAuditId?: string | null;
  initialExtractedJson?: string | null;
  caseId?: string | null;
};

export function NewScanDrawer({
  open,
  onOpenChange,
  onSuccess,
  fromAuditId = null,
  initialExtractedJson = null,
  caseId = null,
}: NewScanDrawerProps) {
  const t = useTranslations("fraud");
  const [files, setFiles] = useState<File[]>([]);
  const [fileError, setFileError] = useState<string | null>(null);
  const [extractedJson, setExtractedJson] = useState(initialExtractedJson ?? "");
  const [seenInitialJson, setSeenInitialJson] = useState(initialExtractedJson);
  const [jsonOpen, setJsonOpen] = useState(Boolean(initialExtractedJson?.trim()));
  const [running, setRunning] = useState(false);
  const [submitError, setSubmitError] = useState<string | null>(null);
  const scanRequest = useRef<AbortController | null>(null);

  useEffect(() => () => scanRequest.current?.abort(), []);

  if (open && initialExtractedJson?.trim() && initialExtractedJson !== seenInitialJson) {
    setSeenInitialJson(initialExtractedJson);
    setExtractedJson(initialExtractedJson);
    setJsonOpen(true);
  }

  useEffect(() => {
    if (!open || !fromAuditId || initialExtractedJson?.trim()) return;
    const controller = new AbortController();
    void fetchAuditExtractedJson(fromAuditId, controller.signal).then((json) => {
      if (!json || controller.signal.aborted) return;
      setExtractedJson(json);
      setJsonOpen(true);
    });
    return () => controller.abort();
  }, [open, fromAuditId, initialExtractedJson]);

  const jsonValidation = validateExtractedJson(extractedJson);
  const hasInput = files.length > 0 || Boolean(extractedJson.trim());
  const canSubmit = hasInput && jsonValidation.valid && !running;

  function resetForm() {
    setFiles([]);
    setFileError(null);
    setExtractedJson("");
    setJsonOpen(false);
    setSubmitError(null);
  }

  async function handleSubmit(event: React.FormEvent) {
    event.preventDefault();
    if (!canSubmit || scanRequest.current) return;
    const request = new AbortController();
    scanRequest.current = request;
    setSubmitError(null);
    setRunning(true);
    try {
      const result = await analyzeDocument(files, {
        extractedDataJson: extractedJson,
        caseId: caseId ?? undefined,
        signal: request.signal,
      });
      request.signal.throwIfAborted();
      toast.success(t("scanComplete", { score: result.risk_score }));
      resetForm();
      onSuccess(result);
    } catch (err) {
      if (!request.signal.aborted) {
        setSubmitError(err instanceof Error ? err.message : t("scanFailed"));
      }
    } finally {
      scanRequest.current = null;
      if (!request.signal.aborted) setRunning(false);
    }
  }

  return (
    <Drawer open={open} onOpenChange={onOpenChange} side="right">
      <DrawerContent size="md">
        <DrawerHeader title={t("newScanTitle")} description={t("newScanDescription")} />
        <DrawerBody>
          <form id="fraud-new-scan-form" onSubmit={handleSubmit} className="flex flex-col gap-5">
            <Field name="files" invalid={fileError ? true : undefined}>
              <FieldLabel>{t("uploadLabel")}</FieldLabel>
              <FileInput
                multiple
                accept={ACCEPTED_TYPES}
                value={files}
                onValueChange={(next) => {
                  setFiles(next);
                  setFileError(null);
                }}
                onReject={(rejections) => {
                  const hasTypeError = rejections.some((r) => r.reasons.includes("file-type"));
                  setFileError(hasTypeError ? t("fileRejectedType") : t("fileRejectedGeneric"));
                }}
                disabled={running}
              >
                <FileInputDropzone>
                  <FileUp className="size-5 text-ink-3" aria-hidden />
                  <p className="text-[13px] font-medium text-ink">{t("uploadDropHint")}</p>
                  <p className="text-xs text-ink-3">{t("uploadFormatsHint")}</p>
                  <FileInputTrigger variant="secondary" size="xs" className="mt-1">
                    {t("browseFiles")}
                  </FileInputTrigger>
                </FileInputDropzone>
                <FileInputList aria-label={t("selectedFilesLabel")}>
                  <FileInputItem>
                    {({ file }) => (
                      <>
                        <FileText aria-hidden />
                        <span className="min-w-0 flex-1 truncate">{file.name}</span>
                        <span className="shrink-0 font-mono text-xs tabular-nums text-ink-3">
                          {formatFileSize(file.size)}
                        </span>
                        <FileInputItemRemove aria-label={t("removeFile", { name: file.name })} />
                      </>
                    )}
                  </FileInputItem>
                </FileInputList>
              </FileInput>
              <FieldDescription>{t("uploadDescription")}</FieldDescription>
              {fileError ? <FieldError match>{fileError}</FieldError> : null}
            </Field>

            <Collapsible
              open={jsonOpen}
              onOpenChange={setJsonOpen}
              className="rounded-lg border border-line bg-raised p-3"
            >
              <CollapsibleTrigger className="w-full justify-between">
                <span className="inline-flex items-center gap-1.5">
                  <ChevronRight
                    className={cn(
                      "size-3.5 text-ink-3 transition-transform duration-150 motion-reduce:transition-none",
                      jsonOpen && "rotate-90",
                    )}
                    aria-hidden
                  />
                  <span>{t("crossCheckTrigger")}</span>
                </span>
                {extractedJson.trim() ? (
                  <span className="rounded-full bg-accent-wash px-2 py-0.5 text-2xs font-medium text-accent-ink">
                    {t("crossCheckActive")}
                  </span>
                ) : null}
              </CollapsibleTrigger>
              <CollapsibleContent>
                <div className="pt-3">
                  <Field name="extracted_data" invalid={jsonValidation.error ? true : undefined}>
                    <FieldLabel>{t("jsonLabel")}</FieldLabel>
                    <Textarea
                      value={extractedJson}
                      onChange={(e) => setExtractedJson(e.target.value)}
                      placeholder={t("jsonPlaceholder")}
                      disabled={running}
                      className="min-h-28 font-mono text-xs"
                    />
                    <FieldDescription>{t("jsonDescription")}</FieldDescription>
                    {jsonValidation.error === "syntax" ? (
                      <FieldError match>{t("jsonInvalidSyntax")}</FieldError>
                    ) : null}
                    {jsonValidation.error === "notObject" ? (
                      <FieldError match>{t("jsonMustBeObject")}</FieldError>
                    ) : null}
                  </Field>
                </div>
              </CollapsibleContent>
            </Collapsible>

            {submitError ? (
              <div
                role="alert"
                className="rounded-lg border border-fail/35 bg-fail-wash px-3.5 py-2.5 text-[13px] text-fail-ink"
              >
                {submitError}
              </div>
            ) : null}
          </form>
        </DrawerBody>
        <DrawerFooter>
          <DrawerClose render={<Button variant="ghost" size="sm" disabled={running} />}>
            {t("cancel")}
          </DrawerClose>
          <Button
            type="submit"
            form="fraud-new-scan-form"
            variant="primary"
            size="sm"
            disabled={!canSubmit}
          >
            {running ? <Loader2 className="size-3.5 animate-spin" aria-hidden /> : null}
            <span>{running ? t("scanning") : t("runScan")}</span>
          </Button>
        </DrawerFooter>
      </DrawerContent>
    </Drawer>
  );
}
