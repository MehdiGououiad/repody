"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { toast } from "@ui-sdk/react/toast";
import { Archive, Copy, MoreHorizontal, Pencil, Plus } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useTranslations } from "next-intl";
import { useMemo, useRef, useState } from "react";
import { useCan } from "@/components/auth/access-context";
import { ListKeysHint, useListKeys } from "@/components/layout/list-keys";
import { RelativeTime } from "@/components/shared/relative-time";
import { Button } from "@/components/ui/button";
import { SearchInput } from "@/components/ui/input";
import { Menu, MenuContent, MenuItem, MenuSeparator, MenuTrigger } from "@/components/ui/menu";
import { confirmAction } from "@/components/ui/overlays";
import { SegmentedControl, SegmentedControlOption } from "@/components/ui/segmented-control";
import { StatusGlyph } from "@/components/ui/status-glyph";
import { TemplateMenu } from "@/components/workflow/template-menu";
import { PublicationBadge } from "@/components/workflow/publication-badge";
import {
  archiveWorkflow,
  duplicateWorkflow,
  getListWorkflowsQueryKey,
  getListWorkflowsQueryOptions,
} from "@/lib/api/generated/core/workflows/workflows";
import { useErrorMessage } from "@/lib/hooks/use-error-message";
import type { CoreWorkflowSummary } from "@/lib/types";

type StatusFilter = "all" | "published" | "draft";

export function CoreWorkflowsCatalog({
  initialWorkflows,
}: {
  initialWorkflows: CoreWorkflowSummary[];
}) {
  const t = useTranslations("workflows");
  const tCore = useTranslations("workflows.builder.core");
  const tCommon = useTranslations("common");
  const errorMessage = useErrorMessage();
  const router = useRouter();
  const queryClient = useQueryClient();
  const canEdit = useCan("case:write");
  const canArchive = useCan("workflow:delete");
  const listRef = useRef<HTMLDivElement>(null);
  useListKeys(listRef);

  const [query, setQuery] = useState("");
  const [filter, setFilter] = useState<StatusFilter>("all");

  const workflowsQuery = useQuery({
    ...getListWorkflowsQueryOptions(),
    initialData: initialWorkflows,
  });

  const duplicate = useMutation({
    mutationFn: (workflow: CoreWorkflowSummary) =>
      duplicateWorkflow(workflow.id, { name: tCore("copyName", { name: workflow.name }) }),
    onSuccess: (copy) => {
      void queryClient.invalidateQueries({ queryKey: getListWorkflowsQueryKey() });
      toast.success(tCore("duplicated", { name: copy.name }));
      router.push(`/workflows/${encodeURIComponent(copy.id)}/edit`);
    },
    onError: (err) => toast.error(errorMessage(err, tCommon("saveFailed"))),
  });

  const archive = useMutation({
    mutationFn: (workflow: CoreWorkflowSummary) => archiveWorkflow(workflow.id),
    onSuccess: (_data, workflow) => {
      void queryClient.invalidateQueries({ queryKey: getListWorkflowsQueryKey() });
      toast.success(tCore("archived", { name: workflow.name }));
    },
    onError: (err) => toast.error(errorMessage(err, tCommon("saveFailed"))),
  });

  const workflows = useMemo(() => workflowsQuery.data ?? [], [workflowsQuery.data]);
  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    return workflows.filter((workflow) => {
      if (filter === "published" && workflow.published_version === null) return false;
      if (filter === "draft" && workflow.published_version !== null) return false;
      if (!q) return true;
      return workflow.name.toLowerCase().includes(q) || workflow.id.toLowerCase().includes(q);
    });
  }, [workflows, query, filter]);

  return (
    <div ref={listRef} className="flex flex-col">
      <div className="flex flex-wrap items-center gap-2 border-b border-line px-4 py-2.5 md:px-5">
        <SearchInput
          value={query}
          onValueChange={setQuery}
          placeholder={t("searchPlaceholder")}
          label={t("searchPlaceholder")}
          clearLabel={tCommon("cancel")}
          className="h-8 w-full max-w-xs"
        />
        <SegmentedControl
          aria-label={t("filterStatus")}
          value={filter}
          onValueChange={(value) => value && setFilter(value as StatusFilter)}
        >
          <SegmentedControlOption value="all">{t("filters.all")}</SegmentedControlOption>
          <SegmentedControlOption value="published">
            {t("filters.published")}
          </SegmentedControlOption>
          <SegmentedControlOption value="draft">{t("filters.draft")}</SegmentedControlOption>
        </SegmentedControl>
        <span className="ms-auto hidden text-xs tabular-nums text-ink-3 sm:inline">
          {filtered.length}
        </span>
        <ListKeysHint />
      </div>

      {filtered.length ? (
        <ul className="divide-y divide-line">
          {filtered.map((workflow) => {
            const published = workflow.published_version !== null;
            const editHref = `/workflows/${encodeURIComponent(workflow.id)}/edit`;
            return (
              <li
                key={workflow.id}
                className="flex items-center justify-between gap-3 px-4 py-3 transition-colors hover:bg-hover md:px-5"
              >
                <Link
                  href={editHref}
                  data-row
                  className="flex min-w-0 flex-1 items-center gap-3 outline-none focus-visible:underline"
                >
                  <StatusGlyph status={published ? "live" : "draft"} />
                  <div className="min-w-0 flex-1">
                    <p className="truncate text-sm font-medium text-ink">{workflow.name}</p>
                    <p className="mt-0.5 flex flex-wrap items-center gap-x-2 text-xs text-ink-3">
                      <span className="font-mono">{workflow.id}</span>
                      <span>·</span>
                      <span>{tCore("revision", { revision: workflow.revision })}</span>
                      <span>·</span>
                      <RelativeTime value={workflow.updated_at} />
                    </p>
                  </div>
                </Link>

                <div className="flex shrink-0 items-center gap-2">
                  <PublicationBadge
                    version={workflow.published_version}
                    unpublishedChanges={workflow.unpublished_changes ?? false}
                  />

                  {canEdit ? (
                    <Menu>
                      <MenuTrigger
                        render={
                          <Button
                            size="icon-xs"
                            variant="ghost"
                            aria-label={tCore("actionsFor", { name: workflow.name })}
                            disabled={duplicate.isPending || archive.isPending}
                          />
                        }
                      >
                        <MoreHorizontal aria-hidden />
                      </MenuTrigger>
                      <MenuContent align="end">
                        <MenuItem render={<Link href={editHref} />}>
                          <Pencil className="size-3.5" aria-hidden />
                          {t("edit")}
                        </MenuItem>
                        <MenuItem onClick={() => duplicate.mutate(workflow)}>
                          <Copy className="size-3.5" aria-hidden />
                          {tCore("duplicate")}
                        </MenuItem>
                        {canArchive ? (
                          <>
                            <MenuSeparator />
                            <MenuItem
                              danger
                              onClick={async () => {
                                const yes = await confirmAction({
                                  title: tCore("archiveTitle", { name: workflow.name }),
                                  description: tCore("archiveHint"),
                                  confirmLabel: tCore("archive"),
                                  cancelLabel: tCommon("cancel"),
                                  danger: true,
                                });
                                if (yes) archive.mutate(workflow);
                              }}
                            >
                              <Archive className="size-3.5" aria-hidden />
                              {tCore("archive")}
                            </MenuItem>
                          </>
                        ) : null}
                      </MenuContent>
                    </Menu>
                  ) : null}
                </div>
              </li>
            );
          })}
        </ul>
      ) : (
        <div className="flex flex-col items-center justify-center gap-3 px-6 py-16 text-center">
          <p className="text-sm text-ink-3">
            {workflows.length ? t("noMatches") : tCore("catalogEmpty")}
          </p>
          {canEdit && !workflows.length ? (
            <div className="flex flex-wrap justify-center gap-2">
              <TemplateMenu size="sm" />
              <Button variant="primary" size="sm" render={<Link href="/workflows/new" />}>
                <Plus aria-hidden />
                {t("createFirst")}
              </Button>
            </div>
          ) : null}
        </div>
      )}
    </div>
  );
}
