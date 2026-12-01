import { notFound } from "next/navigation";
import { getTranslations } from "next-intl/server";
import { coreOrigin } from "@/lib/api/backend-origin";
import { verifySession } from "@/lib/auth/dal";
import { oidcEnabled } from "@/lib/auth/server";
import { showModuleSwitcher } from "@/modules/core/entitlements";
import { fetchEntitlements } from "@/modules/core/server-entitlements";
import { CaseInspector } from "@/modules/pipelines/case-inspector";
import type { ApprovalTask, CaseListResponse, CaseRecord } from "@/modules/pipelines/types";

export const dynamic = "force-dynamic";

async function loadCoreJson<T>(path: string, token: string | null): Promise<T | null> {
  const origin = coreOrigin();
  if (!origin) return null;
  try {
    const res = await fetch(`${origin}${path}`, {
      cache: "no-store",
      headers: token ? { Authorization: `Bearer ${token}` } : undefined,
      signal: AbortSignal.timeout(5000),
    });
    if (!res.ok) return null;
    return (await res.json()) as T;
  } catch {
    return null;
  }
}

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
  if (!showModuleSwitcher(entitlements) && !coreOrigin()) {
    notFound();
  }
  const [{ id }, { approvalId, pipelineId }, token] = await Promise.all([
    params,
    searchParams,
    verifySession(),
  ]);

  const [caseRecord, directApproval, caseLookup, actor] = await Promise.all([
    loadCoreJson<CaseRecord>(`/v1/cases/${encodeURIComponent(id)}`, token),
    approvalId
      ? loadCoreJson<ApprovalTask>(`/v1/approvals/${encodeURIComponent(approvalId)}`, token)
      : null,
    approvalId
      ? null
      : loadCoreJson<CaseListResponse>(`/v1/cases?q=${encodeURIComponent(id)}&limit=10`, token),
    token ? loadCoreJson<{ subject: string }>("/v1/platform/me", token) : null,
  ]);

  if (!caseRecord) {
    notFound();
  }

  let approval = directApproval;
  if (!approval && caseLookup) {
    const matched = caseLookup.items.find((item) => item.id === caseRecord.id);
    if (matched?.approval_id) {
      approval = await loadCoreJson<ApprovalTask>(
        `/v1/approvals/${encodeURIComponent(matched.approval_id)}`,
        token,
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
