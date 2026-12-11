"use client";

import { useMutation } from "@tanstack/react-query";
import Link from "next/link";
import { useTranslations } from "next-intl";
import { useId } from "react";
import { Section } from "@/components/layout/page";
import { Button } from "@/components/ui/button";
import { IngestionSection } from "@/components/workflow/ingestion-section";
import { hasCompleteConditions } from "@/lib/rules/conditions";
import type { DocumentDef, WorkflowRule } from "@/lib/types";
import { startPipeline } from "@/lib/api/generated/core/pipelines/pipelines";
import { createCaseWithFiles } from "@/modules/pipelines/api";
import { workflowSourceAssignments } from "@/modules/pipelines/helpers";
import type { BuilderSync } from "./use-builder-workflow";

type DraftTestProps = {
  name: string;
  documents: DocumentDef[];
  rules: WorkflowRule[];
  locale?: string | null;
  timezone?: string | null;
  files: Record<string, File>;
  onFilesChange: (files: Record<string, File>) => void;
};

function DraftTestSection({
  name,
  documents,
  rules,
  locale,
  timezone,
  files,
  onFilesChange,
}: Readonly<DraftTestProps>) {
  const t = useTranslations("workflows.builder.core");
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
      const dossier = await createCaseWithFiles(
        { external_ref: t("previewName", { name }), input_payload: {} },
        documents.map((doc) => files[doc.id]),
      );
      const sources = workflowSourceAssignments(
        dossier.artifacts ?? [],
        documents.map((doc) => doc.id),
      );
      if (!sources) throw new Error(t("previewFilesMissing"));
      const run = await startPipeline(dossier.id, {
        stages: [
          {
            kind: "idp_documents",
            documents: sources.map((source, index) => ({
              artifact_id: source.artifact_id,
              template: documents[index],
            })),
            rules: rules.filter((rule) => hasCompleteConditions(rule.conditions)),
            locale,
            timezone,
          },
        ],
      });
      return `/cases/${encodeURIComponent(dossier.id)}?pipelineId=${encodeURIComponent(run.id)}`;
    },
  });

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
          {preview.isPending ? t("previewStarting") : t("previewAction")}
        </Button>
        {preview.data ? (
          <Button
            variant="ghost"
            render={<Link href={preview.data} target="_blank" rel="noopener noreferrer" />}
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
      {preview.error ? (
        <p role="alert" className="text-sm text-fail-ink">
          {preview.error.message}
        </p>
      ) : null}
    </Section>
  );
}

export function CorePublishStep({
  rules,
  canEdit,
  deployed,
  sync,
  onPublish,
  ...testProps
}: DraftTestProps & {
  canEdit: boolean;
  deployed: boolean;
  sync: BuilderSync;
  onPublish: () => void;
}) {
  const t = useTranslations("workflows.builder.core");
  const helpId = useId();
  const unfinishedIndex = rules.findIndex((rule) => !hasCompleteConditions(rule.conditions));
  const unfinishedRule = rules[unfinishedIndex];
  const help = unfinishedRule
    ? t("publishUnfinishedRule", {
        name: unfinishedRule.name.trim() || t("ruleNumber", { number: unfinishedIndex + 1 }),
      })
    : t("publishTestWarning");

  return (
    <div className="grid items-start gap-6 xl:grid-cols-2">
      {canEdit ? <DraftTestSection {...testProps} rules={rules} /> : null}
      <Section title={t("publishTitle")} hint={t(deployed ? "publishedHint" : "publishHint")}>
        {canEdit ? (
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
        ) : null}
      </Section>
    </div>
  );
}
