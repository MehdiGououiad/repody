import { notFound } from "next/navigation";
import { getTranslations } from "next-intl/server";
import { Suspense } from "react";
import { Skeleton } from "@/components/ui/skeleton";
import { hasModule } from "@/modules/core/entitlements";
import { fetchEntitlements } from "@/modules/core/server-entitlements";
import { FraudWorkspace } from "@/modules/fraud/fraud-workspace";

export const dynamic = "force-dynamic";

export async function generateMetadata() {
  const t = await getTranslations("fraud");
  return { title: t("title") };
}

export default async function FraudPage() {
  const entitlements = await fetchEntitlements();
  if (!hasModule(entitlements, "fraud")) {
    notFound();
  }
  return (
    <Suspense fallback={<Skeleton.Lines count={8} className="p-6" />}>
      <FraudWorkspace />
    </Suspense>
  );
}
