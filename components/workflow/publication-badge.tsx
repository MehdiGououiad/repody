import { useTranslations } from "next-intl";
import { cn } from "@/lib/utils";

/** What new cases use: a published version, one the draft has moved on from, or nothing yet. */
export function PublicationBadge({
  version,
  unpublishedChanges,
}: {
  version: number | null;
  unpublishedChanges: boolean;
}) {
  const t = useTranslations("workflows.builder.core");
  let tone = "bg-selected text-ink-3";
  if (version !== null) {
    tone = unpublishedChanges ? "bg-warn-wash text-warn-ink" : "bg-pass-wash text-pass-ink";
  }
  return (
    <span
      className={cn(
        "inline-flex h-5 shrink-0 items-center rounded-full px-2 text-xs font-medium",
        tone,
      )}
    >
      {version === null
        ? t("draft")
        : t(unpublishedChanges ? "publishedWithChanges" : "published", { version })}
    </span>
  );
}
