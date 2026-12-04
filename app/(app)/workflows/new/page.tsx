import dynamic from "next/dynamic";
import { BuilderShellLoader } from "@/components/workflow/builder-shell-loader";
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
  const actor = owner === "idp" ? null : await coreWorkflowActor();
  if (actor?.can_edit_workflows) {
    return (
      <NewWorkflowBuilder
        workflow={newWorkflow()}
        core={{ revision: null, publishedVersion: null, canEdit: true }}
      />
    );
  }
  await requirePermission("workflow:write");
  return <NewWorkflowBuilder workflow={newWorkflow()} />;
}
