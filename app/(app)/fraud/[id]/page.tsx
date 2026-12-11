import { notFound } from "next/navigation";
import { getTranslations } from "next-intl/server";
import { cache } from "react";
import { coreServerRequest, readOrNull } from "@/lib/api/core-server";
import { getFraudAnalysis } from "@/lib/api/generated/core/fraud/fraud";
import { hasModule } from "@/modules/core/entitlements";
import { fetchEntitlements } from "@/modules/core/server-entitlements";
import { FraudWorkbench } from "@/modules/fraud/fraud-workbench";

export const dynamic = "force-dynamic";

type Props = { params: Promise<{ id: string }> };

const getAnalysisForPage = cache(async (id: string) => {
  if (!hasModule(await fetchEntitlements(), "fraud")) notFound();
  const analysis = await readOrNull(getFraudAnalysis(id, await coreServerRequest()));
  if (!analysis) notFound();
  return analysis;
});

export async function generateMetadata({ params }: Props) {
  const { id } = await params;
  const [analysis, t] = await Promise.all([getAnalysisForPage(id), getTranslations("fraud")]);
  return { title: analysis.source_filenames[0]?.trim() || t("title") };
}

export default async function FraudAnalysisDetailPage({ params }: Props) {
  const { id } = await params;
  return <FraudWorkbench analysis={await getAnalysisForPage(id)} />;
}
