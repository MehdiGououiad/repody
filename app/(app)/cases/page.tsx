import { notFound } from "next/navigation";
import { getTranslations } from "next-intl/server";
import { Suspense } from "react";
import { Skeleton } from "@/components/ui/skeleton";
import { coreOrigin } from "@/lib/api/backend-origin";
import { showModuleSwitcher } from "@/modules/core/entitlements";
import { fetchEntitlements } from "@/modules/core/server-entitlements";
import { CasesWorkspace } from "@/modules/pipelines/cases-workspace";

export const dynamic = "force-dynamic";

export async function generateMetadata() {
  return { title: (await getTranslations("cases"))("title") };
}

export default async function CasesPage() {
  const entitlements = await fetchEntitlements();
  if (!showModuleSwitcher(entitlements) && !coreOrigin()) {
    notFound();
  }
  return (
    <Suspense fallback={<Skeleton.Lines count={8} className="p-6" />}>
      <CasesWorkspace />
    </Suspense>
  );
}
