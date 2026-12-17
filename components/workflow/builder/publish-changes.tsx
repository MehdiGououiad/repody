"use client";

import { useQuery } from "@tanstack/react-query";
import { useTranslations } from "next-intl";
import { getGetWorkflowVersionQueryOptions } from "@/lib/api/generated/core/workflows/workflows";
import type { DocumentDef, WorkflowRule } from "@/lib/types";
import { workflowChanges } from "@/lib/workflow/changes";
import { rulesForEditor } from "@/lib/workflow/core-editor";

/** What publishing the draft would change in the version cases use now. */
export function PublishChanges({
  workflowId,
  publishedVersion,
  draft,
}: Readonly<{
  workflowId: string;
  publishedVersion: number;
  draft: {
    name: string;
    documents: DocumentDef[];
    rules: WorkflowRule[];
    alwaysApprove: boolean;
  };
}>) {
  const t = useTranslations("workflows.builder.changes");
  const { data: published } = useQuery({
    ...getGetWorkflowVersionQueryOptions(workflowId, publishedVersion),
    staleTime: Number.POSITIVE_INFINITY,
  });
  if (!published) return null;

  const changes = workflowChanges(
    {
      name: published.name,
      documents: published.definition.documents ?? [],
      rules: rulesForEditor(published.definition),
      alwaysApprove: published.definition.always_approve,
    },
    draft,
  );
  return (
    <div className="rounded-md border border-line bg-canvas px-3 py-2 text-xs">
      <p className="font-medium text-ink">
        {t(changes.length > 0 ? "title" : "none", { version: publishedVersion })}
      </p>
      {changes.length > 0 ? (
        <ul className="mt-1.5 max-h-48 list-disc space-y-1 overflow-y-auto ps-4 text-ink-2">
          {changes.map((change) => (
            <li key={JSON.stringify(change)} className="wrap-anywhere">
              {t(change.kind, {
                item: change.item.trim() || t("unnamed"),
                before: "before" in change ? change.before.trim() || t("unnamed") : "",
                document: "document" in change ? change.document.trim() || t("unnamed") : "",
              })}
            </li>
          ))}
        </ul>
      ) : null}
    </div>
  );
}
