import { notFound } from "next/navigation";
import { getTranslations } from "next-intl/server";
import { coreServerRequest, readOrNull } from "@/lib/api/core-server";
import { getFraudAnalysis } from "@/lib/api/generated/core/fraud/fraud";
import { hasModule } from "@/modules/core/entitlements";
import { fetchEntitlements } from "@/modules/core/server-entitlements";
import { FraudWorkbench } from "@/modules/fraud/fraud-workbench";
import { shortAnalysisId } from "@/modules/fraud/helpers";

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
  const analysis = await readOrNull(getFraudAnalysis(id, await coreServerRequest()));
  if (!analysis) {
    notFound();
  }
  return <FraudWorkbench analysis={analysis} />;
}
