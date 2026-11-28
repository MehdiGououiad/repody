"use client";

import { keepPreviousData, useQuery, useQueryClient } from "@tanstack/react-query";
import { useShortcut } from "@ui-sdk/react/shortcuts";
import { AlertTriangle, ChevronLeft, ChevronRight, Eye, Plus, RefreshCw } from "lucide-react";
import { motion } from "motion/react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { useFormatter, useNow, useTranslations } from "next-intl";
import { useRef, useState } from "react";
import { useDebouncedCallback } from "use-debounce";
import { ListKeysHint, useListKeys } from "@/components/layout/list-keys";
import { Page } from "@/components/layout/page";
import { Button } from "@/components/ui/button";
import { SearchInput } from "@/components/ui/input";
import { Kbd } from "@/components/ui/kbd";
import { Meter } from "@/components/ui/meter";
import { SegmentedControl, SegmentedControlOption } from "@/components/ui/segmented-control";
import { Skeleton } from "@/components/ui/skeleton";
import { StatusGlyph } from "@/components/ui/status-glyph";
import { ToggleButton } from "@/components/ui/toolbar";
import { rowEnter } from "@/lib/motion";
import { cn } from "@/lib/utils";
import { listAnalyses } from "./api";
import {
  filterAnalyses,
  formatSourceLabel,
  FRAUD_SEVERITIES,
  severityToGlyph,
  severityToMeterTone,
  shortAnalysisId,
  totalSeverityCount,
} from "./helpers";
import { NewScanDrawer } from "./new-scan-drawer";
import type { FraudAnalysisSummary, FraudSeverity } from "./types";

const PAGE_SIZE = 25;
const LIVE_REFRESH_MS = 15_000;

function RelativeTime({ value }: { value: string }) {
  const format = useFormatter();
  const now = useNow({ updateInterval: 60_000 });
  const date = new Date(value);
  const recent = now.getTime() - date.getTime() < 7 * 24 * 3600 * 1000;
  return (
    <time
      dateTime={date.toISOString()}
      title={format.dateTime(date, { dateStyle: "full", timeStyle: "short" })}
      suppressHydrationWarning
    >
      {recent
        ? format.relativeTime(date, now)
        : format.dateTime(date, { day: "numeric", month: "short" })}
    </time>
  );
}

function AnalysisRow({ item, index }: { item: FraudAnalysisSummary; index: number }) {
  const t = useTranslations("fraud");
  const title = formatSourceLabel(item.source_filenames, t("unnamedDocument"));

  return (
    <motion.li {...rowEnter(index)}>
      <Link
        href={`/fraud/${encodeURIComponent(item.id)}`}
        data-row
        className={cn(
          "group grid min-h-11 grid-cols-[14px_minmax(0,1fr)_auto] items-center gap-3 px-4 py-2 text-[13px] outline-none transition-colors duration-100 hover:bg-hover focus-visible:bg-selected md:grid-cols-[14px_minmax(0,1.5fr)_92px_132px_96px_116px_84px] md:px-5",
          (item.severity === "critical" || item.severity === "high") && "bg-fail-wash/35",
          item.severity === "medium" && "bg-warn-wash/35",
        )}
      >
        <StatusGlyph
          status={severityToGlyph(item.severity)}
          label={t(`severity.${item.severity}`)}
        />

        <span className="flex min-w-0 flex-col gap-0.5 md:flex-row md:items-baseline md:gap-2">
          <span className="truncate font-medium text-ink">{title}</span>
          <span className="shrink-0 font-mono text-xs text-ink-3">{shortAnalysisId(item.id)}</span>
        </span>

        <span className="hidden md:block">
          <span className="inline-flex h-5 items-center rounded-full bg-selected px-2 text-2xs font-medium text-ink-2">
            {t(`mode.${item.mode}`)}
          </span>
        </span>

        <span className="hidden items-center gap-2 md:flex">
          <Meter
            value={item.risk_score}
            min={0}
            max={100}
            tone={severityToMeterTone(item.severity)}
            size="sm"
            aria-label={t("riskScore")}
            className="w-16 shrink-0"
          />
          <span className="w-9 text-end font-mono text-xs font-medium tabular-nums text-ink-2">
            {item.risk_score}
          </span>
        </span>

        <span className="hidden text-xs tabular-nums text-ink-3 md:block">
          {t("findingsCount", { count: item.findings_count })}
        </span>

        <span className="hidden items-center gap-1 md:flex">
          {item.requires_four_eyes ? (
            <span className="inline-flex h-5 items-center gap-1 rounded-full bg-warn-wash px-2 text-2xs font-medium text-warn-ink">
              <Eye className="size-3" aria-hidden />
              {t("queue.fourEyesBadge")}
            </span>
          ) : item.short_circuit_recommended ? (
            <span className="inline-flex h-5 items-center gap-1 rounded-full bg-fail-wash px-2 text-2xs font-medium text-fail-ink">
              <AlertTriangle className="size-3" aria-hidden />
              {t("queue.shortCircuit")}
            </span>
          ) : (
            <span className="text-xs text-ink-3">—</span>
          )}
        </span>

        <span className="text-end text-xs tabular-nums text-ink-3">
          <RelativeTime value={item.created_at} />
        </span>
      </Link>
    </motion.li>
  );
}

export function FraudWorkspace() {
  const t = useTranslations("fraud");
  const router = useRouter();
  const searchParams = useSearchParams();
  const queryClient = useQueryClient();
  const listRef = useRef<HTMLDivElement>(null);
  const searchInputRef = useRef<HTMLInputElement>(null);
  useListKeys(listRef);

  const shouldAutoOpen = searchParams.get("new") === "1";
  const fromAuditId = searchParams.get("fromAudit");
  const prefillJson = searchParams.get("extractedJson");
  const linkedCaseId = searchParams.get("caseId");

  const [drawerOpen, setDrawerOpen] = useState(shouldAutoOpen);
  const [seenAutoOpen, setSeenAutoOpen] = useState(shouldAutoOpen);
  const [severity, setSeverity] = useState<FraudSeverity | null>(null);
  const [fourEyesOnly, setFourEyesOnly] = useState(false);
  const [searchInput, setSearchInput] = useState("");
  const [committedQuery, setCommittedQuery] = useState("");
  const [page, setPage] = useState(1);

  if (shouldAutoOpen !== seenAutoOpen) {
    setSeenAutoOpen(shouldAutoOpen);
    if (shouldAutoOpen) setDrawerOpen(true);
  }

  useShortcut("c", () => setDrawerOpen(true), { description: t("newScan") });
  useShortcut("/", () => searchInputRef.current?.focus(), {
    description: t("filters.searchPlaceholder"),
  });

  const commitSearch = useDebouncedCallback((next: string) => {
    setCommittedQuery(next.trim());
    setPage(1);
  }, 250);

  const offset = (page - 1) * PAGE_SIZE;
  const query = useQuery({
    queryKey: ["fraud", "analyses", { severity, q: committedQuery, limit: PAGE_SIZE, offset }],
    queryFn: ({ signal }) =>
      listAnalyses({ severity, q: committedQuery, limit: PAGE_SIZE, offset }, signal),
    placeholderData: keepPreviousData,
    refetchInterval: page === 1 ? LIVE_REFRESH_MS : false,
  });

  const counts = query.data?.counts_by_severity ?? {
    clean: 0,
    low: 0,
    medium: 0,
    high: 0,
    critical: 0,
  };
  const allCount = totalSeverityCount(counts);
  const fourEyesCount = query.data?.requires_four_eyes_count ?? 0;
  const visibleItems = filterAnalyses(query.data?.items ?? [], { fourEyesOnly });
  const total = fourEyesOnly ? visibleItems.length : (query.data?.total ?? 0);
  const pages = Math.max(1, Math.ceil((query.data?.total ?? 0) / PAGE_SIZE));
  const hasFilters = Boolean(severity || fourEyesOnly || committedQuery);

  function clearFilters() {
    setSeverity(null);
    setFourEyesOnly(false);
    setSearchInput("");
    setCommittedQuery("");
    setPage(1);
  }

  return (
    <Page
      title={t("title")}
      description={t("subtitle")}
      status={
        fourEyesCount > 0 ? (
          <span className="hidden items-center gap-1.5 rounded-full border border-warn/35 bg-warn-wash px-2.5 py-0.5 text-xs font-medium text-warn-ink sm:inline-flex">
            <StatusGlyph status="warning" />
            <span className="tabular-nums">
              {t("queue.fourEyesFlagged", { count: fourEyesCount })}
            </span>
          </span>
        ) : null
      }
      actions={
        <Button type="button" variant="primary" size="sm" onClick={() => setDrawerOpen(true)}>
          <Plus aria-hidden />
          <span>{t("newScan")}</span>
          <Kbd className="max-sm:hidden">C</Kbd>
        </Button>
      }
      toolbar={
        <div className="flex w-full min-w-0 items-center gap-2 overflow-x-auto">
          <SegmentedControl
            aria-label={t("filters.severity")}
            value={severity ?? "all"}
            onValueChange={(value) => {
              setSeverity(value === "all" || !value ? null : (value as FraudSeverity));
              setPage(1);
            }}
          >
            <SegmentedControlOption value="all">
              <span>{t("filters.all")}</span>
              <span className="font-mono text-2xs tabular-nums text-ink-3">{allCount}</span>
            </SegmentedControlOption>
            {FRAUD_SEVERITIES.map((sev) => (
              <SegmentedControlOption key={sev} value={sev}>
                <StatusGlyph status={severityToGlyph(sev)} />
                <span className="max-lg:sr-only">{t(`severity.${sev}`)}</span>
                <span className="font-mono text-2xs tabular-nums text-ink-3">{counts[sev]}</span>
              </SegmentedControlOption>
            ))}
          </SegmentedControl>

          <ToggleButton
            size="sm"
            pressed={fourEyesOnly}
            onPressedChange={(pressed) => {
              setFourEyesOnly(pressed);
              setPage(1);
            }}
          >
            <Eye aria-hidden />
            <span className="max-sm:sr-only">{t("filters.fourEyesOnly")}</span>
            <span className="font-mono text-2xs tabular-nums text-ink-3">{fourEyesCount}</span>
          </ToggleButton>

          <div className="ms-auto flex shrink-0 items-center">
            <SearchInput
              ref={searchInputRef}
              label={t("filters.searchPlaceholder")}
              clearLabel={t("filters.clearSearch")}
              value={searchInput}
              onValueChange={(next: string) => {
                setSearchInput(next);
                commitSearch(next);
              }}
            />
          </div>
        </div>
      }
      bleed
    >
      <div className="flex min-h-[calc(100dvh-6.25rem)] flex-col">
        <div
          ref={listRef}
          className={cn(
            "flex-1 transition-opacity duration-150",
            query.isFetching && !query.isPending && "opacity-75",
          )}
        >
          {query.isPending ? (
            <Skeleton.Lines count={8} className="p-4 md:p-5" />
          ) : query.isError ? (
            <div className="bg-ruled flex flex-col items-center gap-3 px-6 py-20 text-center">
              <p className="flex items-center gap-2 text-[13px] font-semibold text-ink">
                <StatusGlyph status="failed" />
                {t("queue.offlineTitle")}
              </p>
              <p className="max-w-md text-[13px] text-ink-3">{t("queue.offlineHint")}</p>
              <div className="mt-2 flex flex-wrap items-center justify-center gap-2">
                <Button
                  type="button"
                  variant="secondary"
                  size="sm"
                  onClick={() => void query.refetch()}
                >
                  <RefreshCw aria-hidden />
                  {t("queue.retry")}
                </Button>
                <Button
                  type="button"
                  variant="primary"
                  size="sm"
                  onClick={() => setDrawerOpen(true)}
                >
                  <Plus aria-hidden />
                  {t("newScan")}
                </Button>
              </div>
            </div>
          ) : visibleItems.length === 0 ? (
            <div className="bg-ruled flex flex-col items-center gap-2.5 px-6 py-24 text-center">
              <p className="text-[13px] font-semibold text-ink">
                {hasFilters ? t("queue.emptyFilteredTitle") : t("queue.emptyTitle")}
              </p>
              <p className="max-w-md text-[13px] text-ink-3">
                {hasFilters ? t("queue.emptyFilteredHint") : t("queue.emptyHint")}
              </p>
              {hasFilters ? (
                <Button
                  type="button"
                  variant="secondary"
                  size="sm"
                  className="mt-2"
                  onClick={clearFilters}
                >
                  {t("filters.clearAll")}
                </Button>
              ) : (
                <Button
                  type="button"
                  variant="primary"
                  size="sm"
                  className="mt-2"
                  onClick={() => setDrawerOpen(true)}
                >
                  <Plus aria-hidden />
                  {t("queue.emptyCta")}
                </Button>
              )}
            </div>
          ) : (
            <div>
              <div className="hidden grid-cols-[14px_minmax(0,1.5fr)_92px_132px_96px_116px_84px] items-center gap-3 border-b border-line bg-canvas/95 px-5 py-2 text-xs font-medium text-ink-3 md:grid">
                <span />
                <span>{t("queue.columnDocument")}</span>
                <span>{t("queue.columnMode")}</span>
                <span>{t("queue.columnRisk")}</span>
                <span>{t("queue.columnFindings")}</span>
                <span>{t("queue.columnFlags")}</span>
                <span className="text-end">{t("queue.columnWhen")}</span>
              </div>
              <ul className="divide-y divide-line">
                {visibleItems.map((item, idx) => (
                  <AnalysisRow key={item.id} item={item} index={idx} />
                ))}
              </ul>
            </div>
          )}
        </div>

        <div className="sticky bottom-0 flex h-9 items-center justify-between gap-2 border-t border-line bg-panel/90 px-4 text-xs text-ink-3 backdrop-blur-md md:px-5">
          <span className="flex items-center gap-3 tabular-nums">
            {t("queue.total", { total })}
            <ListKeysHint />
          </span>
          {!fourEyesOnly && pages > 1 ? (
            <div className="flex items-center gap-1">
              <span className="me-1 tabular-nums">{t("queue.page", { page, pages })}</span>
              <Button
                type="button"
                variant="ghost"
                size="icon-xs"
                onClick={() => setPage((p) => Math.max(1, p - 1))}
                disabled={page <= 1}
                aria-label={t("queue.previous")}
              >
                <ChevronLeft aria-hidden />
              </Button>
              <Button
                type="button"
                variant="ghost"
                size="icon-xs"
                onClick={() => setPage((p) => Math.min(pages, p + 1))}
                disabled={page >= pages}
                aria-label={t("queue.next")}
              >
                <ChevronRight aria-hidden />
              </Button>
            </div>
          ) : null}
        </div>
      </div>

      <NewScanDrawer
        open={drawerOpen}
        onOpenChange={setDrawerOpen}
        fromAuditId={fromAuditId}
        initialExtractedJson={prefillJson}
        caseId={linkedCaseId}
        onSuccess={(created) => {
          setDrawerOpen(false);
          void queryClient.invalidateQueries({ queryKey: ["fraud", "analyses"] });
          router.push(`/fraud/${encodeURIComponent(created.id)}`);
        }}
      />
    </Page>
  );
}
