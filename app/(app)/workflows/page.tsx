import { dehydrate, HydrationBoundary } from "@tanstack/react-query";
import { Plus } from "lucide-react";
import Link from "next/link";
import { getTranslations } from "next-intl/server";
import { Suspense } from "react";
import { Page } from "@/components/layout/page";
import { Button } from "@/components/ui/button";
import { Kbd } from "@/components/ui/kbd";
import { Skeleton } from "@/components/ui/skeleton";
import { WorkflowsList } from "@/components/workflow/workflows-list";
import { coreWorkflowActor, listCoreWorkflows } from "@/lib/api/core-workflows-server";
import { $server, fetchAccess } from "@/lib/api/server";
import { getQueryClient } from "@/lib/query/get-query-client";

export async function generateMetadata() {
  return { title: (await getTranslations("nav"))("workflows") };
}

export default async function WorkflowsPage() {
  const [tNav, t, access, coreActor] = await Promise.all([
    getTranslations("nav"),
    getTranslations("workflows.builder.core"),
    fetchAccess(),
    coreWorkflowActor(),
  ]);
  const queryClient = getQueryClient();
  const showLegacy = access.permissions.includes("workflow:read");
  if (showLegacy) void queryClient.prefetchQuery($server.queryOptions("get", "/v1/workflows"));
  const coreWorkflows = coreActor ? await listCoreWorkflows() : [];

  return (
    <Page
      description={(await getTranslations("pageHints"))("workflows")}
      title={tNav("workflows")}
      bleed
      actions={
        coreActor?.can_edit_workflows || access.permissions.includes("workflow:write") ? (
          <Button variant="primary" render={<Link href="/workflows/new" />}>
            <Plus />
            {tNav("newWorkflow")}
            <Kbd className="ms-1">C</Kbd>
          </Button>
        ) : null
      }
    >
      {coreActor ? (
        <section className="border-b border-line p-4 md:px-5">
          <h2 className="text-sm font-medium text-ink">{t("catalogTitle")}</h2>
          {coreWorkflows.length ? (
            <ul className="mt-2 divide-y divide-line">
              {coreWorkflows.map((workflow) => (
                <li key={workflow.id} className="flex items-center justify-between gap-3 py-2">
                  <Link
                    href={`/workflows/${encodeURIComponent(workflow.id)}/edit?owner=core`}
                    className="min-w-0 truncate text-sm font-medium text-accent-ink hover:underline"
                  >
                    {workflow.name}
                  </Link>
                  <span className="text-xs text-ink-3">
                    {workflow.published_version
                      ? t("published", { version: workflow.published_version })
                      : t("draft")}
                  </span>
                </li>
              ))}
            </ul>
          ) : (
            <p className="mt-2 text-sm text-ink-3">{t("catalogEmpty")}</p>
          )}
        </section>
      ) : null}
      {coreActor && access.permissions.includes("workflow:write") ? (
        <div className="border-b border-line p-4 md:px-5">
          <Button variant="secondary" size="sm" render={<Link href="/workflows/new?owner=idp" />}>
            {t("newLegacy")}
          </Button>
        </div>
      ) : null}
      {showLegacy ? (
        <HydrationBoundary state={dehydrate(queryClient)}>
          <Suspense fallback={<Skeleton.Lines count={6} className="p-4" />}>
            <WorkflowsList />
          </Suspense>
        </HydrationBoundary>
      ) : null}
    </Page>
  );
}
