"use client";

import { useQuery, useQueryClient } from "@tanstack/react-query";
import { toast } from "@ui-sdk/react/toast";
import { ChevronLeft, ChevronRight, Paperclip, Plus, RefreshCw, ShieldCheck } from "lucide-react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { useFormatter, useTranslations } from "next-intl";
import { useMemo, useRef, useState } from "react";
import { useDebouncedCallback } from "use-debounce";
import { useCan } from "@/components/auth/access-context";
import { ListKeysHint, useListKeys } from "@/components/layout/list-keys";
import { Page } from "@/components/layout/page";
import { RelativeTime } from "@/components/shared/relative-time";
import { Button } from "@/components/ui/button";
import { SearchInput } from "@/components/ui/input";
import { Kbd } from "@/components/ui/kbd";
import { SegmentedControl, SegmentedControlOption } from "@/components/ui/segmented-control";
import { Skeleton } from "@/components/ui/skeleton";
import { StatusGlyph } from "@/components/ui/status-glyph";
import { useHydrated } from "@/lib/hooks/use-hydrated";
import { cn } from "@/lib/utils";
import { verifyAuditChain } from "@/lib/api/generated/core/audit/audit";
import {
  getListCasesQueryKey,
  getListCasesQueryOptions,
} from "@/lib/api/generated/core/cases/cases";
import {
  getGetPlatformSummaryQueryKey,
  getGetPlatformSummaryQueryOptions,
} from "@/lib/api/generated/core/platform/platform";
import { caseStatusToGlyph, matchesWorklistFilter, statusToneClass } from "./helpers";
import { NewPipelineDrawer } from "./new-pipeline-drawer";
import type { AuditChainVerification, CaseSummaryItem, WorklistFilter } from "./types";
import { useErrorMessage } from "@/lib/hooks/use-error-message";

const PAGE_SIZE = 25;
const REFRESH_MS = 10_000;

function KpiTile({ label, value, tone }: { label: string; value: number | null; tone?: string }) {
  const format = useFormatter();
  return (
    <div className="flex min-w-0 flex-col gap-1 px-4 py-3 md:px-5">
      <span className="text-xs font-medium text-ink-3">{label}</span>
      <span
        className={cn(
          "text-[22px] font-semibold leading-tight tracking-[-0.02em] text-ink tabular-nums",
          tone,
        )}
      >
        {value === null ? "—" : format.number(value)}
      </span>
    </div>
  );
}

function CaseRow({ item }: { item: CaseSummaryItem }) {
  const t = useTranslations("cases");
  const effectiveStatus = item.approval_status ?? item.status;
  const glyph = caseStatusToGlyph(effectiveStatus);
  const href = item.approval_id
    ? `/cases/${encodeURIComponent(item.id)}?approvalId=${encodeURIComponent(item.approval_id)}`
    : `/cases/${encodeURIComponent(item.id)}`;

  const needsAttention =
    effectiveStatus === "waiting_checker" || effectiveStatus === "returned_to_maker";
  const failed = effectiveStatus === "rejected" || effectiveStatus === "failed";

  return (
    <li>
      <Link
        href={href}
        data-row
        className={cn(
          "group grid min-h-11 grid-cols-[14px_minmax(0,1fr)_auto] items-center gap-3 px-4 py-2 text-[13px] outline-none transition-colors duration-100 hover:bg-hover focus-visible:bg-selected md:grid-cols-[14px_minmax(0,1.5fr)_136px_156px_72px_96px_16px] md:px-5",
          needsAttention && "bg-warn-wash/30",
          failed && "bg-fail-wash/30",
        )}
      >
        <StatusGlyph status={glyph} label={t(`statusLabels.${effectiveStatus}`)} />
        <span className="flex min-w-0 flex-col sm:flex-row sm:items-baseline sm:gap-2">
          <span className="truncate font-medium text-ink">{item.external_ref || item.id}</span>
          {item.external_ref ? (
            <span className="truncate font-mono text-xs text-ink-3">{item.id}</span>
          ) : null}
        </span>

        <span className="hidden md:flex">
          <span
            className={cn(
              "inline-flex h-5 items-center rounded-full border px-2 text-2xs font-medium",
              statusToneClass(item.status),
            )}
          >
            {t(`statusLabels.${item.status}`)}
          </span>
        </span>

        <span className="hidden md:flex">
          {item.approval_status ? (
            <span
              className={cn(
                "inline-flex h-5 items-center gap-1 rounded-full border px-2 text-2xs font-medium",
                statusToneClass(item.approval_status),
              )}
            >
              <StatusGlyph status={caseStatusToGlyph(item.approval_status)} className="size-3" />
              <span className="truncate">{t(`statusLabels.${item.approval_status}`)}</span>
            </span>
          ) : (
            <span className="text-xs text-ink-3">{t("noApprovalBadge")}</span>
          )}
        </span>

        <span className="hidden items-center justify-end gap-1 text-xs tabular-nums text-ink-3 md:flex">
          <Paperclip className="size-3" aria-hidden />
          <span>{item.artifact_count}</span>
        </span>

        <span className="text-end text-xs tabular-nums text-ink-3">
          <RelativeTime value={item.updated_at} />
        </span>

        <ChevronRight
          className="hidden size-3.5 text-ink-3 opacity-0 transition-opacity duration-100 group-hover:opacity-100 group-focus-visible:opacity-100 md:block"
          aria-hidden
        />
      </Link>
    </li>
  );
}

export function CasesWorkspace() {
  const t = useTranslations("cases");
  const errorMessage = useErrorMessage();
  const searchParams = useSearchParams();
  const hydrated = useHydrated();
  const queryClient = useQueryClient();
  const listRef = useRef<HTMLDivElement>(null);
  useListKeys(listRef);

  const canCreate = useCan("case:write");
  const canVerifyChain = useCan("audit:verify");
  const shouldAutoOpen = canCreate && searchParams.get("new") === "1";
  const initialRef = searchParams.get("ref");
  const fraudAnalysisId = searchParams.get("fraudAnalysisId") ?? searchParams.get("fraudId");
  const auditId = searchParams.get("auditId") ?? searchParams.get("fromAudit");

  const [manualOpen, setManualOpen] = useState(false);
  const [dismissedAutoOpen, setDismissedAutoOpen] = useState(false);
  const drawerOpen = manualOpen || (shouldAutoOpen && !dismissedAutoOpen);
  const setDrawerOpen = (next: boolean) => {
    setManualOpen(next);
    if (!next && shouldAutoOpen) setDismissedAutoOpen(true);
  };
  const [filter, setFilter] = useState<WorklistFilter>("all");
  const [searchText, setSearchText] = useState("");
  const [committedQuery, setCommittedQuery] = useState("");
  const [page, setPage] = useState(1);
  const [verifying, setVerifying] = useState(false);
  const [auditChain, setAuditChain] = useState<AuditChainVerification | null>(null);

  const commitSearch = useDebouncedCallback((value: string) => {
    setCommittedQuery(value.trim());
    setPage(1);
  }, 250);

  const summaryQuery = useQuery({
    ...getGetPlatformSummaryQueryOptions(),
    refetchInterval: (q) => (q.state.status === "error" ? false : REFRESH_MS),
    retry: 1,
  });

  const serverStatusParam =
    filter === "waiting_checker"
      ? "waiting_checker"
      : filter === "waiting_maker"
        ? "waiting_maker"
        : undefined;
  const usesClientBucket = filter === "resolved";

  const casesQuery = useQuery({
    ...getListCasesQueryOptions({
      status: serverStatusParam,
      q: committedQuery || undefined,
      limit: usesClientBucket ? 100 : PAGE_SIZE,
      offset: usesClientBucket ? 0 : (page - 1) * PAGE_SIZE,
    }),
    refetchInterval: (q) => (q.state.status === "error" ? false : REFRESH_MS),
    retry: 1,
  });

  // Keep the streamed server markup stable until this workspace hydrates.
  const cases = hydrated ? casesQuery.data : undefined;
  const visibleItems = useMemo(() => {
    const raw = cases?.items ?? [];
    if (!usesClientBucket) return raw;
    return raw.filter((item) => matchesWorklistFilter(item, filter));
  }, [cases?.items, filter, usesClientBucket]);

  const totalCount = usesClientBucket ? visibleItems.length : (cases?.total ?? 0);
  const totalPages = Math.max(1, Math.ceil(totalCount / PAGE_SIZE));
  const pagedItems = usesClientBucket
    ? visibleItems.slice((page - 1) * PAGE_SIZE, page * PAGE_SIZE)
    : visibleItems;

  const summary = hydrated ? summaryQuery.data : undefined;
  const pendingMakerCount = summary ? summary.pending_maker + summary.returned_to_maker : null;
  const waitingCheckerCount = summary ? summary.waiting_checker : null;
  const approvedCount = summary ? summary.approved : null;
  const rejectedCount = summary ? summary.rejected : null;
  const resolvedCount = summary ? summary.approved + summary.rejected : null;

  async function handleVerifyAuditChain() {
    setVerifying(true);
    try {
      const result = await verifyAuditChain();
      setAuditChain(result);
      if (result.valid) {
        toast.success(t("auditChainValid", { count: result.checked_count }));
      } else {
        toast.error(t("auditChainBroken", { id: result.first_broken_id ?? "unknown" }));
      }
    } catch (err) {
      toast.error(errorMessage(err, t("verifyFailed")));
    } finally {
      setVerifying(false);
    }
  }

  function handleClearFilters() {
    commitSearch.cancel();
    setFilter("all");
    setSearchText("");
    setCommittedQuery("");
    setPage(1);
  }

  const isFiltered = filter !== "all" || committedQuery.length > 0;

  return (
    <>
      <Page
        title={t("title")}
        description={t("subtitle")}
        bleed
        status={
          auditChain ? (
            <output
              className={cn(
                "inline-flex items-center gap-1.5 rounded-full border px-2.5 py-0.5 text-xs font-medium tabular-nums",
                auditChain.valid
                  ? "border-pass/40 bg-pass-wash text-pass-ink"
                  : "border-fail/40 bg-fail-wash text-fail-ink",
              )}
            >
              <StatusGlyph status={auditChain.valid ? "passed" : "failed"} className="size-3" />
              <span>
                {auditChain.valid
                  ? t("chainVerifiedBadge", { count: auditChain.checked_count })
                  : t("chainBrokenBadge")}
              </span>
            </output>
          ) : null
        }
        actions={
          <>
            {canVerifyChain ? (
              <Button
                variant="secondary"
                size="sm"
                onClick={handleVerifyAuditChain}
                disabled={verifying}
              >
                <ShieldCheck className="size-3.5 text-pass-ink" aria-hidden />
                <span>{t("verifyAuditChain")}</span>
              </Button>
            ) : null}
            {canCreate ? (
              <Button variant="primary" size="sm" onClick={() => setDrawerOpen(true)}>
                <Plus className="size-3.5" aria-hidden />
                <span>{t("newPipeline")}</span>
                <Kbd className="max-sm:hidden">C</Kbd>
              </Button>
            ) : null}
          </>
        }
        toolbar={
          <>
            <SegmentedControl
              aria-label={t("filterStatusLabel")}
              value={filter}
              onValueChange={(next) => {
                if (!next) return;
                setFilter(next as WorklistFilter);
                setPage(1);
              }}
            >
              <SegmentedControlOption value="all">
                <span>{t("filterAll")}</span>
                {summary ? (
                  <span className="text-2xs tabular-nums text-ink-3">{summary.total_cases}</span>
                ) : null}
              </SegmentedControlOption>
              <SegmentedControlOption value="waiting_maker">
                <span>{t("filterPendingMaker")}</span>
                {pendingMakerCount !== null ? (
                  <span className="text-2xs tabular-nums text-ink-3">{pendingMakerCount}</span>
                ) : null}
              </SegmentedControlOption>
              <SegmentedControlOption value="waiting_checker">
                <span>{t("filterWaitingChecker")}</span>
                {waitingCheckerCount !== null ? (
                  <span className="text-2xs tabular-nums text-ink-3">{waitingCheckerCount}</span>
                ) : null}
              </SegmentedControlOption>
              <SegmentedControlOption value="resolved">
                <span>{t("filterResolved")}</span>
                {resolvedCount !== null ? (
                  <span className="text-2xs tabular-nums text-ink-3">{resolvedCount}</span>
                ) : null}
              </SegmentedControlOption>
            </SegmentedControl>

            <div className="ms-auto flex flex-1 items-center justify-end gap-1.5">
              <SearchInput
                label={t("searchPlaceholder")}
                clearLabel={t("clearSearch")}
                value={searchText}
                onValueChange={(next: string) => {
                  setSearchText(next);
                  commitSearch(next);
                }}
              />
            </div>
          </>
        }
      >
        <div className="flex min-h-[calc(100dvh-6.25rem)] flex-col">
          <div className="grid grid-cols-2 border-b border-line bg-panel md:grid-cols-4 [&>*]:border-line max-md:[&>*:nth-child(odd)]:border-e max-md:[&>*:nth-child(-n+2)]:border-b md:[&>*:not(:last-child)]:border-e">
            <KpiTile label={t("kpiPendingMaker")} value={pendingMakerCount} />
            <KpiTile
              label={t("kpiWaitingChecker")}
              value={waitingCheckerCount}
              tone={waitingCheckerCount && waitingCheckerCount > 0 ? "text-warn-ink" : undefined}
            />
            <KpiTile
              label={t("kpiApproved")}
              value={approvedCount}
              tone={approvedCount && approvedCount > 0 ? "text-pass-ink" : undefined}
            />
            <KpiTile
              label={t("kpiRejected")}
              value={rejectedCount}
              tone={rejectedCount && rejectedCount > 0 ? "text-fail-ink" : undefined}
            />
          </div>

          <div className="hidden h-8 grid-cols-[14px_minmax(0,1.5fr)_136px_156px_72px_96px_16px] items-center gap-3 border-b border-line bg-raised px-5 text-xs font-medium text-ink-3 md:grid">
            <span />
            <span>{t("colReference")}</span>
            <span>{t("colPipelineStatus")}</span>
            <span>{t("colApprovalStatus")}</span>
            <span className="text-end">{t("colArtifacts")}</span>
            <span className="text-end">{t("colUpdated")}</span>
            <span />
          </div>

          <div ref={listRef} className="flex flex-1 flex-col">
            {!hydrated || casesQuery.isLoading ? (
              <Skeleton.Lines count={8} className="p-5" />
            ) : casesQuery.isError ? (
              <div className="bg-ruled flex flex-1 flex-col items-center justify-center gap-2.5 px-6 py-20 text-center">
                <p className="flex items-center gap-2 text-[13px] font-medium text-ink">
                  <StatusGlyph status="failed" />
                  <span>{t("offlineTitle")}</span>
                </p>
                <p className="max-w-md text-[13px] text-ink-3">{t("offlineHint")}</p>
                <div className="mt-2 flex items-center gap-2">
                  <Button
                    variant="secondary"
                    size="sm"
                    onClick={() => {
                      void casesQuery.refetch();
                      void summaryQuery.refetch();
                    }}
                  >
                    <RefreshCw className="size-3.5" aria-hidden />
                    <span>{t("retry")}</span>
                  </Button>
                  {canCreate ? (
                    <Button variant="primary" size="sm" onClick={() => setDrawerOpen(true)}>
                      <Plus className="size-3.5" aria-hidden />
                      <span>{t("newPipeline")}</span>
                    </Button>
                  ) : null}
                </div>
              </div>
            ) : pagedItems.length === 0 ? (
              <div className="bg-ruled flex flex-1 flex-col items-center justify-center gap-2 px-6 py-24 text-center">
                <p className="text-[13px] font-medium text-ink">
                  {isFiltered ? t("emptyFilteredTitle") : t("emptyTitle")}
                </p>
                <p className="max-w-sm text-[13px] text-ink-3">
                  {isFiltered ? t("emptyFilteredHint") : t("emptyHint")}
                </p>
                {isFiltered ? (
                  <Button
                    className="mt-2"
                    variant="secondary"
                    size="sm"
                    onClick={handleClearFilters}
                  >
                    {t("clearFilters")}
                  </Button>
                ) : canCreate ? (
                  <Button
                    className="mt-2"
                    variant="primary"
                    size="sm"
                    onClick={() => setDrawerOpen(true)}
                  >
                    <Plus className="size-3.5" aria-hidden />
                    <span>{t("launchFirstPipeline")}</span>
                  </Button>
                ) : null}
              </div>
            ) : (
              <ul className="divide-y divide-line">
                {pagedItems.map((item) => (
                  <CaseRow key={item.id} item={item} />
                ))}
              </ul>
            )}
          </div>

          <div className="sticky bottom-0 flex h-9 items-center justify-between gap-2 border-t border-line bg-panel/90 px-4 text-xs text-ink-3 backdrop-blur-md md:px-5">
            <span className="flex items-center gap-3 tabular-nums">
              <span>{t("totalCases", { total: totalCount })}</span>
              <ListKeysHint />
            </span>
            {totalPages > 1 ? (
              <div className="flex items-center gap-1">
                <span className="me-1 tabular-nums">
                  {t("pageIndicator", { page, pages: totalPages })}
                </span>
                <Button
                  variant="ghost"
                  size="icon-xs"
                  onClick={() => setPage((p) => Math.max(1, p - 1))}
                  disabled={page <= 1}
                  aria-label={t("previousPage")}
                >
                  <ChevronLeft />
                </Button>
                <Button
                  variant="ghost"
                  size="icon-xs"
                  onClick={() => setPage((p) => Math.min(totalPages, p + 1))}
                  disabled={page >= totalPages}
                  aria-label={t("nextPage")}
                >
                  <ChevronRight />
                </Button>
              </div>
            ) : null}
          </div>
        </div>
      </Page>

      <NewPipelineDrawer
        key={`${initialRef ?? ""}|${fraudAnalysisId ?? ""}|${auditId ?? ""}`}
        open={drawerOpen}
        onOpenChange={setDrawerOpen}
        initialRef={initialRef}
        fraudAnalysisId={fraudAnalysisId}
        auditId={auditId}
        onCreated={() => {
          void queryClient.invalidateQueries({ queryKey: getListCasesQueryKey() });
          void queryClient.invalidateQueries({ queryKey: getGetPlatformSummaryQueryKey() });
        }}
      />
    </>
  );
}
