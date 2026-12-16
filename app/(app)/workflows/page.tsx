import { Plus } from "lucide-react";
import Link from "next/link";
import { notFound } from "next/navigation";
import { getTranslations } from "next-intl/server";
import { Page } from "@/components/layout/page";
import { Button } from "@/components/ui/button";
import { Kbd } from "@/components/ui/kbd";
import { TemplateMenu } from "@/components/workflow/template-menu";
import { CoreWorkflowsCatalog } from "@/components/workflow/core-workflows-catalog";
import { coreServerRequest, fetchCoreActor, readOrNull } from "@/lib/api/core-server";
import { listWorkflows } from "@/lib/api/generated/core/workflows/workflows";
import { hasModule } from "@/modules/core/entitlements";
import { fetchEntitlements } from "@/modules/core/server-entitlements";

export const dynamic = "force-dynamic";

export async function generateMetadata() {
  return { title: (await getTranslations("nav"))("workflows") };
}

export default async function WorkflowsPage() {
  const entitlements = await fetchEntitlements();
  if (!hasModule(entitlements, "idp")) {
    notFound();
  }
  const [tNav, tHints, actor, workflows] = await Promise.all([
    getTranslations("nav"),
    getTranslations("pageHints"),
    fetchCoreActor(),
    coreServerRequest().then(
      async (request) => (await readOrNull(listWorkflows(undefined, request))) ?? [],
    ),
  ]);

  return (
    <Page
      description={tHints("workflows")}
      title={tNav("workflows")}
      bleed
      actions={
        actor?.permissions.includes("case:write") ? (
          <>
            <TemplateMenu />
            <Button variant="primary" render={<Link href="/workflows/new" />}>
              <Plus />
              {tNav("newWorkflow")}
              <Kbd className="ms-1">C</Kbd>
            </Button>
          </>
        ) : null
      }
    >
      <CoreWorkflowsCatalog initialWorkflows={workflows} />
    </Page>
  );
}
