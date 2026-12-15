"use client";

import { useMutation, useQuery } from "@tanstack/react-query";
import { toast } from "@ui-sdk/react/toast";
import { useTranslations } from "next-intl";
import { Section } from "@/components/layout/page";
import { RelativeTime } from "@/components/shared/relative-time";
import { Button } from "@/components/ui/button";
import { confirmAction } from "@/components/ui/overlays";
import {
  getListWorkflowVersionsQueryOptions,
  getWorkflowVersion,
} from "@/lib/api/generated/core/workflows/workflows";
import { useErrorMessage } from "@/lib/hooks/use-error-message";
import type { CoreWorkflow } from "@/lib/types";

/** The published versions, newest first. Going back to one puts it in the draft, to publish again. */
export function VersionHistory({
  workflowId,
  publishedVersion,
  canRestore,
  onRestore,
}: {
  workflowId: string;
  publishedVersion: number;
  canRestore: boolean;
  onRestore: (name: string, definition: CoreWorkflow["definition"]) => boolean;
}) {
  const t = useTranslations("workflows.builder.versions");
  const tCommon = useTranslations("common");
  const errorMessage = useErrorMessage();
  const versions = useQuery(getListWorkflowVersionsQueryOptions(workflowId));

  const restore = useMutation({
    mutationFn: (version: number) => getWorkflowVersion(workflowId, version),
    onSuccess: ({ version, name, definition }) => {
      if (onRestore(name, definition)) toast.success(t("restored", { version }));
      else toast.error(t("notEditable"));
    },
    onError: (error) => toast.error(errorMessage(error, t("failed"))),
  });

  const askRestore = async (version: number) => {
    const yes = await confirmAction({
      title: t("restoreTitle", { version }),
      description: t("restoreHint"),
      confirmLabel: t("restore"),
      cancelLabel: tCommon("cancel"),
    });
    if (yes) restore.mutate(version);
  };

  return (
    <Section title={t("title")} hint={t("hint")}>
      {versions.error ? (
        <p role="alert" className="text-sm text-fail-ink">
          {errorMessage(versions.error, t("failed"))}
        </p>
      ) : null}
      <ul className="divide-y divide-line">
        {versions.data?.map(({ version, name, published_at }) => (
          <li key={version} className="flex min-h-11 items-center gap-3 py-2 text-sm">
            <span className="shrink-0 font-medium tabular-nums text-ink">
              {t("version", { version })}
            </span>
            <span className="min-w-0 flex-1 truncate text-xs text-ink-3">
              {name} · <RelativeTime value={published_at} />
            </span>
            {version === publishedVersion ? (
              <span className="shrink-0 text-xs text-pass-ink">{t("inUse")}</span>
            ) : null}
            {canRestore ? (
              <Button
                variant="ghost"
                size="xs"
                aria-label={t("restoreTitle", { version })}
                disabled={restore.isPending}
                onClick={() => void askRestore(version)}
              >
                {t("restore")}
              </Button>
            ) : null}
          </li>
        ))}
      </ul>
    </Section>
  );
}
