import { notFound } from "next/navigation";
import { getTranslations } from "next-intl/server";
import { fetchCoreServer } from "@/lib/api/core-server";
import { verifySession } from "@/lib/auth/dal";
import { oidcEnabled } from "@/lib/auth/server";
import { hasCore } from "@/modules/core/entitlements";
import { fetchEntitlements } from "@/modules/core/server-entitlements";
import { CaseInspector } from "@/modules/pipelines/case-inspector";
import type { ApprovalTask, CaseListResponse, CaseRecord } from "@/modules/pipelines/types";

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
  const [{ id }, { approvalId, pipelineId }, token] = await Promise.all([
    params,
    searchParams,
    verifySession(),
  ]);

  const [caseRecord, directApproval, caseLookup, actor] = await Promise.all([
    fetchCoreServer<CaseRecord>(`/v1/cases/${encodeURIComponent(id)}`, { token }),
    approvalId
      ? fetchCoreServer<ApprovalTask>(`/v1/approvals/${encodeURIComponent(approvalId)}`, { token })
      : null,
    approvalId
      ? null
      : fetchCoreServer<CaseListResponse>(`/v1/cases?q=${encodeURIComponent(id)}&limit=10`, {
          token,
        }),
    token ? fetchCoreServer<{ subject: string }>("/v1/platform/me", { token }) : null,
  ]);

  if (!caseRecord) {
    notFound();
  }

  let approval = directApproval?.case_id === caseRecord.id ? directApproval : null;
  if (!approval && caseLookup) {
    const matched = caseLookup.items.find((item) => item.id === caseRecord.id);
    if (matched?.approval_id) {
      approval = await fetchCoreServer<ApprovalTask>(
        `/v1/approvals/${encodeURIComponent(matched.approval_id)}`,
        { token },
      );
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
