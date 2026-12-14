"use client";

import { formatFileSize } from "@ui-sdk/react/file-input";
import { toast } from "@ui-sdk/react/toast";
import { ChevronRight, FileText, FileUp, Loader2 } from "lucide-react";
import { useTranslations } from "next-intl";
import { useEffect, useEffectEvent, useState } from "react";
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
import { validateExtractedJson } from "./helpers";
import { useFraudScan } from "./use-fraud-scan";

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
  onSuccess: (analysisId: string) => void;
  initialExtractedJson?: string | null;
  caseId?: string | null;
};

function ScanRecoveryNotice({
  pending,
  restored,
  onSeparate,
}: Readonly<{ pending: boolean; restored: boolean; onSeparate: () => void }>) {
  const t = useTranslations("fraud");
  let message: string | null = null;
  if (pending) {
    message = t("pendingScan");
  } else if (restored) {
    message = t("restoredScan");
  }
  return (
    <div className="flex flex-col items-start gap-2 text-sm">
      {message ? <output>{message}</output> : null}
      <Button type="button" variant="secondary" size="sm" onClick={onSeparate}>
        {t("separateScan")}
      </Button>
    </div>
  );
}

export function NewScanDrawer({
  open,
  onOpenChange,
  onSuccess,
  initialExtractedJson = null,
  caseId = null,
}: NewScanDrawerProps) {
  const t = useTranslations("fraud");
  const [files, setFiles] = useState<File[]>([]);
  const [fileError, setFileError] = useState<string | null>(null);
  const [extractedJson, setExtractedJson] = useState(initialExtractedJson ?? "");
  const [jsonOpen, setJsonOpen] = useState(Boolean(initialExtractedJson?.trim()));
  const scan = useFraudScan(open);
  const running = scan.running;

  const finish = useEffectEvent((analysisId: string) => {
    toast.success(t("scanComplete"));
    resetForm();
    onSuccess(analysisId);
  });
  useEffect(() => {
    if (open && scan.analysisId) finish(scan.analysisId);
  }, [open, scan.analysisId]);

  const jsonValidation = validateExtractedJson(extractedJson);
  const hasInput = files.length > 0 || Boolean(caseId?.trim());
  const canSubmit = !running && (scan.reconnect || (hasInput && jsonValidation.valid));

  function actionLabel() {
    if (running) return t("scanning");
    if (scan.reconnect) return t("reconnectScan");
    return scan.pending ? t("retryScan") : t("runScan");
  }

  function resetForm() {
    setFiles([]);
    setFileError(null);
    setExtractedJson("");
    setJsonOpen(false);
    scan.reset();
  }

  function handleSubmit(event: React.FormEvent) {
    event.preventDefault();
    if (!canSubmit) return;
    scan.start({
      files,
      extracted_data: extractedJson.trim() || undefined,
      case_id: caseId?.trim() || undefined,
    });
  }

  function handleOpenChange(next: boolean) {
    // Closing stops following the scan; an accepted active scan stays resumable on reopen/reload.
    if (!next && !scan.reconnect && !scan.running) scan.reset();
    onOpenChange(next);
  }

  return (
    <Drawer open={open} onOpenChange={handleOpenChange} dismissible={!running} side="right">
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
                disabled={running || scan.reconnect}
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
                      disabled={running || scan.reconnect}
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

            {scan.pending || scan.reconnect || scan.restored ? (
              <ScanRecoveryNotice
                pending={scan.pending}
                restored={scan.restored}
                onSeparate={scan.separate}
              />
            ) : null}
            {scan.error ? (
              <div
                role="alert"
                className="rounded-lg border border-fail/35 bg-fail-wash px-3.5 py-2.5 text-[13px] text-fail-ink"
              >
                {scan.error.message || t("scanFailed")}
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
            <span>{actionLabel()}</span>
          </Button>
        </DrawerFooter>
      </DrawerContent>
    </Drawer>
  );
}
