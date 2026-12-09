import { notFound } from "next/navigation";
import { getTranslations } from "next-intl/server";
import { coreServerRequest, fetchCoreActor, readOrNull } from "@/lib/api/core-server";
import { getApproval } from "@/lib/api/generated/core/approvals/approvals";
import { getCase, listCases } from "@/lib/api/generated/core/cases/cases";
import { oidcEnabled } from "@/lib/auth/server";
import { hasCore } from "@/modules/core/entitlements";
import { fetchEntitlements } from "@/modules/core/server-entitlements";
import { CaseInspector } from "@/modules/pipelines/case-inspector";

export const dynamic = "force-dynamic";

export async function generateMetadata({ params }: { params: Promise<{ id: string }> }) {
  const [{ id }, t] = await Promise.all([params, getTranslations("cases")]);
  return { title: `${id} · ${t("title")}` };
}

export default async function CaseDetailPage({
  params,
  searchParams,
}: {
  params: Promise<{ id: string }>;
  searchParams: Promise<{ approvalId?: string; pipelineId?: string }>;
}) {
  const entitlements = await fetchEntitlements();
  if (!hasCore(entitlements)) {
    notFound();
  }
  const [{ id }, { approvalId, pipelineId }, request] = await Promise.all([
    params,
    searchParams,
    coreServerRequest(),
  ]);

  const [caseRecord, directApproval, caseLookup, actor] = await Promise.all([
    readOrNull(getCase(id, request)),
    approvalId ? readOrNull(getApproval(approvalId, request)) : null,
    approvalId ? null : readOrNull(listCases({ q: id, limit: 10 }, request)),
    fetchCoreActor(),
  ]);

  if (!caseRecord) {
    notFound();
  }

  let approval = directApproval?.case_id === caseRecord.id ? directApproval : null;
  if (!approval && caseLookup) {
    const matched = caseLookup.items.find((item) => item.id === caseRecord.id);
    if (matched?.approval_id) {
      approval = await readOrNull(getApproval(matched.approval_id, await coreServerRequest()));
    }
  }

  return (
    <CaseInspector
      initialCase={caseRecord}
      initialApproval={approval}
      pipelineId={pipelineId}
      currentActorSub={actor?.subject ?? null}
      oidcEnabled={oidcEnabled}
    />
  );
}
