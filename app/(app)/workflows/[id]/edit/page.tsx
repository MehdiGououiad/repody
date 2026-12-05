import dynamic from "next/dynamic";
import { notFound } from "next/navigation";
import { getTranslations } from "next-intl/server";
import { Section } from "@/components/layout/page";
import { BuilderShellLoader } from "@/components/workflow/builder-shell-loader";
import { legacyIdpConfigured } from "@/lib/api/backend-origin";
import { coreWorkflowActor, readCoreWorkflow } from "@/lib/api/core-workflows-server";
import { fetchWorkflow } from "@/lib/api/server";
import { workflowForEditor } from "@/lib/workflow/core-editor";
import { newWorkflow } from "@/lib/workflow/new-items";

const EditWorkflowBuilder = dynamic(
  () =>
    import("@/components/workflow/builder-shell").then((m) => ({
      default: m.EditWorkflowBuilder,
    })),
  { loading: () => <BuilderShellLoader /> },
);

export default async function WorkflowBuilderPage({
  params,
  searchParams,
}: {
  params: Promise<{ id: string }>;
  searchParams: Promise<{ owner?: string }>;
}) {
  const [{ id }, { owner }] = await Promise.all([params, searchParams]);
  if (!legacyIdpConfigured() && owner === "idp") notFound();
  if (owner === "core" || !legacyIdpConfigured()) {
    const actor = await coreWorkflowActor();
    if (!actor) notFound();
    const draft = await readCoreWorkflow(id);
    if (!draft) notFound();
    const workflow = workflowForEditor(draft, newWorkflow());
    if (!workflow) {
      const t = await getTranslations("workflows.builder.core");
      return (
        <Section title={draft.name}>
          <p>{t("advancedRules")}</p>
        </Section>
      );
    }
    return (
      <EditWorkflowBuilder
        workflow={workflow}
        core={{
          revision: draft.revision,
          publishedVersion: draft.published_version,
          canEdit: actor.can_edit_workflows,
          locale: draft.definition.locale,
          timezone: draft.definition.timezone,
        }}
      />
    );
  }
  const workflow = await fetchWorkflow(id);
  if (!workflow) notFound();

  return <EditWorkflowBuilder workflow={workflow} />;
}
