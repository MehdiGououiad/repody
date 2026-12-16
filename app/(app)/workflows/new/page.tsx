import dynamic from "next/dynamic";
import { notFound, redirect } from "next/navigation";
import { getLocale, getTranslations } from "next-intl/server";
import { BuilderShellLoader } from "@/components/workflow/builder-shell-loader";
import { fetchCoreActor } from "@/lib/api/core-server";
import { newWorkflow } from "@/lib/workflow/new-items";
import { isTemplateId, workflowFromTemplate } from "@/lib/workflow/templates";
import { hasModule } from "@/modules/core/entitlements";
import { fetchEntitlements } from "@/modules/core/server-entitlements";

const NewWorkflowBuilder = dynamic(
  () =>
    import("@/components/workflow/builder-shell").then((m) => ({
      default: m.NewWorkflowBuilder,
    })),
  { loading: () => <BuilderShellLoader /> },
);

export async function generateMetadata() {
  const t = await getTranslations("nav");
  return { title: t("newWorkflow") };
}

export default async function NewWorkflowPage({
  searchParams,
}: {
  searchParams: Promise<{ template?: string }>;
}) {
  const [entitlements, actor, { template }] = await Promise.all([
    fetchEntitlements(),
    fetchCoreActor(),
    searchParams,
  ]);
  if (!hasModule(entitlements, "idp")) {
    notFound();
  }
  if (!actor?.permissions.includes("case:write")) {
    redirect("/workflows");
  }
  const workflow = isTemplateId(template)
    ? workflowFromTemplate(template, await getLocale())
    : newWorkflow();
  return <NewWorkflowBuilder workflow={workflow} />;
}
