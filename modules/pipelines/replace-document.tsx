"use client";

import { toast } from "@ui-sdk/react/toast";
import { FileUp } from "lucide-react";
import { useTranslations } from "next-intl";
import { FileInput, FileInputTrigger } from "@/components/ui/file-input";
import { confirmAction } from "@/components/ui/overlays";
import { UPLOAD_ACCEPT } from "@/lib/uploads";

/** Choose the right file for a document sent by mistake, and have the case read again with it. */
export function ReplaceDocument({
  name,
  disabled,
  onReplace,
}: Readonly<{ name: string; disabled: boolean; onReplace: (file: File) => Promise<void> }>) {
  const t = useTranslations("cases");
  const tCommon = useTranslations("common");

  async function choose(file: File | undefined) {
    if (!file) return;
    const confirmed = await confirmAction({
      title: t("replaceTitle", { name }),
      description: t("replaceHint", { file: file.name }),
      confirmLabel: t("replaceConfirm"),
      cancelLabel: tCommon("cancel"),
    });
    if (confirmed) await onReplace(file);
  }

  return (
    <FileInput
      accept={UPLOAD_ACCEPT}
      value={[]}
      disabled={disabled}
      onValueChange={([file]) => void choose(file)}
      onReject={() => toast.error(t("sourceDocumentsInvalid"))}
    >
      <FileInputTrigger variant="ghost" size="xs" aria-label={t("replaceDocumentNamed", { name })}>
        <FileUp aria-hidden />
        {t("replaceDocument")}
      </FileInputTrigger>
    </FileInput>
  );
}
