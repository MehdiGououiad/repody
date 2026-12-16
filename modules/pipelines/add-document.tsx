"use client";

import { toast } from "@ui-sdk/react/toast";
import { FilePlus2 } from "lucide-react";
import { useTranslations } from "next-intl";
import { useState } from "react";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogBackdrop,
  DialogBody,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Field, FieldLabel } from "@/components/ui/field";
import { FileInput, FileInputTrigger } from "@/components/ui/file-input";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { UPLOAD_ACCEPT } from "@/lib/uploads";
import type { DocumentTemplate } from "./helpers";

/** Choose a file missing from the case, say what it is, and have the case read again with it. */
export function AddDocument({
  templates,
  disabled,
  onAdd,
}: Readonly<{
  templates: readonly DocumentTemplate[];
  disabled: boolean;
  onAdd: (file: File, templateId: string) => Promise<void>;
}>) {
  const t = useTranslations("cases");
  const tCommon = useTranslations("common");
  const [file, setFile] = useState<File | null>(null);
  const [open, setOpen] = useState(false);
  const [picked, setPicked] = useState<string | null>(null);
  const templateId = templates.length === 1 ? templates[0].id : picked;

  return (
    <>
      <FileInput
        accept={UPLOAD_ACCEPT}
        value={[]}
        disabled={disabled}
        onValueChange={([chosen]) => {
          if (!chosen) return;
          setFile(chosen);
          setPicked(null);
          setOpen(true);
        }}
        onReject={() => toast.error(t("sourceDocumentsInvalid"))}
      >
        <FileInputTrigger variant="ghost" size="xs">
          <FilePlus2 aria-hidden />
          {t("addDocument")}
        </FileInputTrigger>
      </FileInput>
      <Dialog open={open} onOpenChange={setOpen}>
        <DialogBackdrop />
        <DialogContent size="sm">
          <form
            onSubmit={(event) => {
              event.preventDefault();
              if (!file || !templateId) return;
              setOpen(false);
              void onAdd(file, templateId);
            }}
          >
            <DialogHeader>
              <DialogTitle>{t("addDocumentTitle")}</DialogTitle>
              <DialogDescription>
                {t("addDocumentHint", { file: file?.name ?? "" })}
              </DialogDescription>
            </DialogHeader>
            {templates.length > 1 ? (
              <DialogBody>
                <Field name="template">
                  <FieldLabel>{t("addDocumentKind")}</FieldLabel>
                  <Select value={picked} onValueChange={setPicked}>
                    <SelectTrigger className="h-8 w-full">
                      <SelectValue placeholder={t("workflowTemplatePlaceholder")} />
                    </SelectTrigger>
                    <SelectContent>
                      {templates.map(({ id, name }) => (
                        <SelectItem key={id} value={id}>
                          {name}
                        </SelectItem>
                      ))}
                    </SelectContent>
                  </Select>
                </Field>
              </DialogBody>
            ) : null}
            <DialogFooter>
              <Button type="button" variant="ghost" onClick={() => setOpen(false)}>
                {tCommon("cancel")}
              </Button>
              <Button type="submit" variant="primary" disabled={!templateId}>
                {t("addDocumentConfirm")}
              </Button>
            </DialogFooter>
          </form>
        </DialogContent>
      </Dialog>
    </>
  );
}
