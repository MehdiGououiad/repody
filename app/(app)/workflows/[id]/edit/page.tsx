import dynamic from "next/dynamic";
import { notFound, redirect } from "next/navigation";
import { getTranslations } from "next-intl/server";
import { Section } from "@/components/layout/page";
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

export default async function WorkflowBuilderPage({ params }: { params: Promise<{ id: string }> }) {
  const [entitlements, actor, { id }] = await Promise.all([
    fetchEntitlements(),
    fetchCoreActor(),
    params,
  ]);
  if (!hasModule(entitlements, "idp")) {
    notFound();
  }
  if (!actor?.permissions.includes("case:write")) {
    redirect("/unauthorized");
  }
  const draft = await readOrNull(getWorkflow(id, await coreServerRequest()));
  if (!draft) notFound();
  const workflow = workflowForEditor(draft, newWorkflow());
  if (!workflow) {
    const t = await getTranslations("workflows.builder.core");
    return (
      <div className="p-6">
        <Section title={draft.name}>
          <p className="text-sm text-ink-3">{t("advancedRules")}</p>
        </Section>
      </div>
    );
  }
  return <EditWorkflowBuilder workflow={workflow} />;
}
