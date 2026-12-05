import dynamic from "next/dynamic";
import { notFound, redirect } from "next/navigation";
import { BuilderShellLoader } from "@/components/workflow/builder-shell-loader";
import { legacyIdpConfigured } from "@/lib/api/backend-origin";
import { coreWorkflowActor } from "@/lib/api/core-workflows-server";
import { requirePermission } from "@/lib/api/server";
import { newWorkflow } from "@/lib/workflow/new-items";

const NewWorkflowBuilder = dynamic(
  () =>
    import("@/components/workflow/builder-shell").then((m) => ({
      default: m.NewWorkflowBuilder,
    })),
  { loading: () => <BuilderShellLoader /> },
);

export default async function NewWorkflowPage({
  searchParams,
}: {
  searchParams: Promise<{ owner?: string }>;
}) {
  const { owner } = await searchParams;
  const legacyIdp = legacyIdpConfigured();
  if (!legacyIdp && owner === "idp") notFound();
  const actor = owner === "idp" ? null : await coreWorkflowActor();
  if (actor?.can_edit_workflows) {
    return (
      <NewWorkflowBuilder
        workflow={newWorkflow()}
        core={{ revision: null, publishedVersion: null, canEdit: true }}
      />
    );
  }
  if (!legacyIdp) redirect("/workflows");
  await requirePermission("workflow:write");
  return <NewWorkflowBuilder workflow={newWorkflow()} />;
}
