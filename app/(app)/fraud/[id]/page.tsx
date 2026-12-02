import { notFound } from "next/navigation";
import { getTranslations } from "next-intl/server";
import { fetchCoreServer } from "@/lib/api/core-server";
import { hasModule } from "@/modules/core/entitlements";
import { fetchEntitlements } from "@/modules/core/server-entitlements";
import { FraudWorkbench } from "@/modules/fraud/fraud-workbench";
import { shortAnalysisId } from "@/modules/fraud/helpers";
import type { FraudAnalysis } from "@/modules/fraud/types";

export const dynamic = "force-dynamic";

export async function generateMetadata({ params }: { params: Promise<{ id: string }> }) {
  const [t, { id }] = await Promise.all([getTranslations("fraud"), params]);
  return { title: `${shortAnalysisId(id)} · ${t("title")}` };
}

export default async function FraudAnalysisDetailPage({
  params,
}: {
  params: Promise<{ id: string }>;
}) {
  const entitlements = await fetchEntitlements();
  if (!hasModule(entitlements, "fraud")) {
    notFound();
  }
  const { id } = await params;
  const analysis = await fetchCoreServer<FraudAnalysis>(
    `/v1/fraud/analyses/${encodeURIComponent(id)}`,
  );
  if (!analysis) {
    notFound();
  }
  return <FraudWorkbench analysis={analysis} />;
}
