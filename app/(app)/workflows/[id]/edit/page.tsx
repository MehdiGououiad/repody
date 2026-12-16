import dynamic from "next/dynamic";
import { notFound, redirect } from "next/navigation";
import { getTranslations } from "next-intl/server";
import { cache } from "react";
import { Page } from "@/components/layout/page";
import { BuilderShellLoader } from "@/components/workflow/builder-shell-loader";
import { coreServerRequest, fetchCoreActor, readOrNull } from "@/lib/api/core-server";
import { getWorkflow } from "@/lib/api/generated/core/workflows/workflows";
import { workflowForEditor } from "@/lib/workflow/core-editor";
import { newWorkflow } from "@/lib/workflow/new-items";
import { hasModule } from "@/modules/core/entitlements";
import { fetchEntitlements } from "@/modules/core/server-entitlements";

const EditWorkflowBuilder = dynamic(
  () =>
    import("@/components/workflow/builder-shell").then((m) => ({
      default: m.EditWorkflowBuilder,
    })),
  { loading: () => <BuilderShellLoader /> },
);

type Props = { params: Promise<{ id: string }> };

const getDraft = cache(async (id: string) => {
  const [entitlements, actor] = await Promise.all([fetchEntitlements(), fetchCoreActor()]);
  if (!hasModule(entitlements, "idp")) {
    notFound();
  }
  // Without `case:write` the builder opens read-only.
  if (!actor?.permissions.includes("case:read")) {
    redirect("/unauthorized");
  }
  const draft = await readOrNull(getWorkflow(id, await coreServerRequest()));
  if (!draft) notFound();
  return draft;
});

export async function generateMetadata({ params }: Props) {
  const { id } = await params;
  const draft = await getDraft(id);
  return { title: draft.name };
}

export default async function WorkflowBuilderPage({ params }: Props) {
  const { id } = await params;
  const draft = await getDraft(id);
  const workflow = workflowForEditor(draft, newWorkflow());
  if (!workflow) {
    const t = await getTranslations("workflows.builder.core");
    return (
      <Page title={draft.name}>
        <p className="text-sm text-ink-3">{t("advancedRules")}</p>
      </Page>
    );
  }
  return <EditWorkflowBuilder workflow={workflow} />;
}
