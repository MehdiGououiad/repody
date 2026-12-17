"use client";

import { useMutation } from "@tanstack/react-query";
import Link from "next/link";
import { useTranslations } from "next-intl";
import { useId } from "react";
import { Section } from "@/components/layout/page";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { IngestionSection } from "@/components/workflow/ingestion-section";
import { useErrorMessage } from "@/lib/hooks/use-error-message";
import { isCompleteRule } from "@/lib/rules/conditions";
import type { DocumentDef, CoreWorkflow, WorkflowRule } from "@/lib/types";
import { coreRules } from "@/lib/workflow/core-editor";
import { LaunchRecovery, useLaunchIntent } from "@/modules/pipelines/launch-intent";
import { PublishChanges } from "./publish-changes";
import { VersionHistory } from "./version-history";
import type { BuilderSync } from "./use-builder-workflow";

type DraftTestProps = {
  workflowId: string;
  name: string;
  documents: DocumentDef[];
  rules: WorkflowRule[];
  locale?: string | null;
  timezone?: string | null;
  files: Record<string, File>;
  onFilesChange: (files: Record<string, File>) => void;
};

function DraftTestSection({
  workflowId,
  name,
  documents,
  rules,
  locale,
  timezone,
  files,
  onFilesChange,
}: Readonly<DraftTestProps>) {
  const t = useTranslations("workflows.builder.core");
  const errorMessage = useErrorMessage();
  const intent = useLaunchIntent(workflowId);
  const action = intent.pending ? t("retryPreview") : t("previewAction");
  const helpId = useId();
  const hasTemplates =
    documents.length > 0 &&
    documents.every(
      (doc) =>
        doc.documentType.trim() &&
        (doc.schema.some((field) => field.name.trim()) || doc.markdownExtraction),
    );
  let help: string | null = null;
  if (!hasTemplates) {
    help = t("previewNeedsFields");
  } else if (documents.some((doc) => !files[doc.id])) {
    help = t("previewNeedsSamples");
  }
  const preview = useMutation({
    mutationFn: async () => {
      const run = await intent.submit(
        {
          external_ref: t("previewName", { name }),
          stages: [
            {
              kind: "idp_draft",
              documents,
              rules: coreRules(rules.filter(isCompleteRule)),
              locale,
              timezone,
            },
          ],
        },
        documents.map((doc) => files[doc.id]),
      );
      if (!run) return null;
      return `/cases/${encodeURIComponent(run.case_id)}?pipelineId=${encodeURIComponent(run.id)}`;
    },
  });

  const previewHref = preview.data ?? intent.acceptedPath;

  return (
    <Section title={t("previewTitle")} hint={t("previewHint")}>
      <IngestionSection documents={documents} files={files} onFilesChange={onFilesChange} />
      <div className="flex flex-wrap items-center gap-3">
        <Button
          onClick={() => preview.mutate()}
          disabled={Boolean(help) || preview.isPending}
          focusableWhenDisabled
          aria-describedby={help ? helpId : undefined}
        >
          {preview.isPending ? t("previewStarting") : action}
        </Button>
        {previewHref ? (
          <Button
            variant="ghost"
            render={<Link href={previewHref} target="_blank" rel="noopener noreferrer" />}
          >
            {t("openPreview")}
          </Button>
        ) : null}
      </div>
      {help ? (
        <p id={helpId} className="text-xs text-ink-3">
          {help}
        </p>
      ) : null}
      {intent.pending && !preview.isPending ? (
        <LaunchRecovery
          onSeparate={() => {
            intent.clear();
            preview.reset();
          }}
        />
      ) : null}
      {preview.error ? (
        <p role="alert" className="text-sm text-fail-ink">
          {errorMessage(preview.error, t("previewFailed"))}
        </p>
      ) : null}
    </Section>
  );
}

export function CorePublishStep({
  rules,
  alwaysApprove,
  onAlwaysApproveChange,
  canEdit,
  canPublish,
  publishedVersion,
  sync,
  onPublish,
  onRestore,
  ...testProps
}: DraftTestProps & {
  alwaysApprove: boolean;
  onAlwaysApproveChange: (always: boolean) => void;
  canEdit: boolean;
  canPublish: boolean;
  publishedVersion: number | null;
  sync: BuilderSync;
  onPublish: () => void;
  onRestore: (name: string, definition: CoreWorkflow["definition"]) => void;
}) {
  const t = useTranslations("workflows.builder.core");
  const helpId = useId();
  const approveId = useId();
  const unfinishedIndex = rules.findIndex((rule) => !isCompleteRule(rule));
  const unfinishedRule = rules[unfinishedIndex];
  const help = unfinishedRule
    ? t("publishUnfinishedRule", {
        name: unfinishedRule.name.trim() || t("ruleNumber", { number: unfinishedIndex + 1 }),
      })
    : t("publishTestWarning");

  return (
    <div className="grid items-start gap-6 xl:grid-cols-2">
      {canEdit ? (
        <DraftTestSection key={testProps.workflowId} {...testProps} rules={rules} />
      ) : null}
      <div className="flex flex-col gap-6">
        <Section title={t("approvalTitle")} hint={t("approvalHint")}>
          <label
            htmlFor={approveId}
            className="flex min-h-11 cursor-pointer items-center gap-2.5 text-sm text-ink"
          >
            <Checkbox
              id={approveId}
              checked={alwaysApprove}
              disabled={!canEdit}
              onCheckedChange={(checked) => onAlwaysApproveChange(Boolean(checked))}
            />
            {t("approvalAlways")}
          </label>
        </Section>
        <Section
          title={t("publishTitle")}
          hint={t(publishedVersion !== null ? "publishedHint" : "publishHint")}
        >
          {publishedVersion !== null ? (
            <PublishChanges
              workflowId={testProps.workflowId}
              publishedVersion={publishedVersion}
              draft={{ name: testProps.name, documents: testProps.documents, rules, alwaysApprove }}
            />
          ) : null}
          {canPublish ? (
            <>
              <p id={helpId} className="text-xs text-ink-3">
                {help}
              </p>
              <Button
                variant="primary"
                onClick={onPublish}
                disabled={sync !== "idle" || Boolean(unfinishedRule)}
                focusableWhenDisabled
                aria-describedby={helpId}
              >
                {sync === "deploying" ? t("publishing") : t("publishAction")}
              </Button>
            </>
          ) : (
            <p className="text-sm text-ink-2">{t("publishNeedsAdmin")}</p>
          )}
        </Section>
        {publishedVersion !== null ? (
          <VersionHistory
            workflowId={testProps.workflowId}
            publishedVersion={publishedVersion}
            canRestore={canEdit && sync === "idle"}
            onRestore={onRestore}
          />
        ) : null}
      </div>
    </div>
  );
}
