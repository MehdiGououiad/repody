import dynamic from "next/dynamic";
import { notFound, redirect } from "next/navigation";
import { getTranslations } from "next-intl/server";
import { BuilderShellLoader } from "@/components/workflow/builder-shell-loader";
import { fetchCoreActor } from "@/lib/api/core-server";
import { newWorkflow } from "@/lib/workflow/new-items";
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

export default async function NewWorkflowPage() {
  const [entitlements, actor] = await Promise.all([fetchEntitlements(), fetchCoreActor()]);
  if (!hasModule(entitlements, "idp")) {
    notFound();
  }
  if (!actor?.permissions.includes("case:write")) {
    redirect("/workflows");
  }
  return <NewWorkflowBuilder workflow={newWorkflow()} />;
}
