"use client";

import { useTranslations } from "next-intl";
import { Select, SelectContent, SelectItem, SelectTrigger } from "@/components/ui/select";
import { DocumentDefOutputExpectedKind } from "@/lib/api/generated/core/model";
import type { DocumentDef } from "@/lib/types";

const NONE = "none";
const KINDS = Object.values(DocumentDefOutputExpectedKind);

/** The kind of document a file must be. A file of another kind is sent to a person. */
export function ExpectedKindSelect({
  value,
  onChange,
}: Readonly<{
  value: DocumentDef["expectedKind"];
  onChange: (value: DocumentDef["expectedKind"]) => void;
}>) {
  const t = useTranslations("workflows.builder.docSource");
  const tKinds = useTranslations("documentKinds");

  return (
    <Select
      value={value ?? NONE}
      onValueChange={(next: string | null) => onChange(KINDS.find((kind) => kind === next) ?? null)}
    >
      <SelectTrigger aria-label={t("expectedKindLabel")} className="w-auto max-w-48 shrink-0">
        <span className="truncate">{value ? tKinds(value) : t("expectedKindNone")}</span>
      </SelectTrigger>
      <SelectContent>
        <SelectItem value={NONE} label={t("expectedKindNone")}>
          {t("expectedKindNone")}
        </SelectItem>
        {KINDS.map((kind) => (
          <SelectItem key={kind} value={kind} label={tKinds(kind)}>
            {tKinds(kind)}
          </SelectItem>
        ))}
      </SelectContent>
    </Select>
  );
}
