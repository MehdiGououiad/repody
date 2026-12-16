import { notFound } from "next/navigation";
import { getTranslations } from "next-intl/server";
import { cache } from "react";
import { coreServerRequest, readOrNull } from "@/lib/api/core-server";
import { getApproval } from "@/lib/api/generated/core/approvals/approvals";
import { getCase, listCases } from "@/lib/api/generated/core/cases/cases";
import { listCasePipelines } from "@/lib/api/generated/core/pipelines/pipelines";
import { oidcEnabled } from "@/lib/auth/server";
import { hasCore } from "@/modules/core/entitlements";
import { fetchEntitlements } from "@/modules/core/server-entitlements";
import { CaseInspector } from "@/modules/pipelines/case-inspector";

export const dynamic = "force-dynamic";

const getCaseForPage = cache(async (id: string) => {
  if (!hasCore(await fetchEntitlements())) notFound();
  const caseRecord = await readOrNull(getCase(id, await coreServerRequest()));
  if (!caseRecord) notFound();
  return caseRecord;
});

export async function generateMetadata({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  const [caseRecord, t] = await Promise.all([getCaseForPage(id), getTranslations("cases")]);
  return { title: caseRecord.external_ref?.trim() || t("title") };
}

export default async function CaseDetailPage({
  params,
  searchParams,
}: {
  params: Promise<{ id: string }>;
  searchParams: Promise<{ approvalId?: string; pipelineId?: string; list?: string }>;
}) {
  const [{ id }, { approvalId, pipelineId, list }] = await Promise.all([params, searchParams]);
  const caseRecord = await getCaseForPage(id);
  const request = await coreServerRequest();

  const [directApproval, caseLookup, latestPipelines] = await Promise.all([
    approvalId ? readOrNull(getApproval(approvalId, request)) : null,
    approvalId ? null : readOrNull(listCases({ q: id, limit: 10 }, request)),
    pipelineId ? null : readOrNull(listCasePipelines(id, { limit: 1 }, request)),
  ]);

  let approval = directApproval?.case_id === caseRecord.id ? directApproval : null;
  if (!approval && caseLookup) {
    const matched = caseLookup.items.find((item) => item.id === caseRecord.id);
    if (matched?.approval_id) {
      approval = await readOrNull(getApproval(matched.approval_id, await coreServerRequest()));
    }
  }
  const resolvedPipelineId = pipelineId ?? latestPipelines?.[0]?.id;

  return (
    <CaseInspector
      initialCase={caseRecord}
      initialApproval={approval}
      pipelineId={resolvedPipelineId}
      list={list}
      oidcEnabled={oidcEnabled}
    />
  );
}
