"use client";

import { skipToken, useQuery, useQueryClient } from "@tanstack/react-query";
import { toast } from "@ui-sdk/react/toast";
import {
  Check,
  ChevronDown,
  ChevronRight,
  Copy,
  ExternalLink,
  Paperclip,
  RefreshCw,
  RotateCcw,
  ShieldCheck,
  Trash2,
} from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useFormatter, useLocale, useMessages, useTranslations } from "next-intl";
import { use, useEffect, useRef, useState } from "react";
import { AccessProvider, useCan } from "@/components/auth/access-context";
import { Crumb, Page } from "@/components/layout/page";
import { AppLink } from "@/components/ui/app-link";
import { Person } from "@/components/shared/person";
import { Button } from "@/components/ui/button";
import { confirmAction } from "@/components/ui/overlays";
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible";
import { ResizableGroup, ResizableHandle, ResizablePanel } from "@/components/ui/resizable";
import { Skeleton } from "@/components/ui/skeleton";
import { StatusGlyph } from "@/components/ui/status-glyph";
import { Tabs, TabsList, TabsPanel, TabsTab } from "@/components/ui/tabs";
import {
  Timeline,
  TimelineContent,
  TimelineIndicator,
  TimelineItem,
} from "@/components/ui/timeline";
import { Tooltip } from "@/components/ui/tooltip";
import { useCopyToClipboard } from "@/lib/hooks/use-copy-to-clipboard";
import { useMediaQuery } from "@/lib/hooks/use-media-query";
import { cn, formatBytes } from "@/lib/utils";
import { isTransientApiError } from "@/lib/api/api-error";
import {
  createApproval,
  getApproval,
  getGetApprovalQueryKey,
  getGetApprovalQueryOptions,
} from "@/lib/api/generated/core/approvals/approvals";
import {
  getListAuditEventsQueryKey,
  getListAuditEventsQueryOptions,
  verifyAuditChain,
} from "@/lib/api/generated/core/audit/audit";
import {
  deleteCase,
  getDownloadCaseArtifactUrl,
  getGetCaseQueryKey,
  getGetCaseQueryOptions,
  getListCasesQueryKey,
  getListCasesQueryOptions,
} from "@/lib/api/generated/core/cases/cases";
import type { PipelineRunResponse } from "@/lib/api/generated/core/model";
import { cancelPipeline, rerunPipeline } from "@/lib/api/generated/core/pipelines/pipelines";
import { getGetPlatformSummaryQueryKey } from "@/lib/api/generated/core/platform/platform";
import { casePipelinePollInterval, fetchCaseIdpReports, fetchCasePipeline } from "./api";
import { DocumentViewer } from "./document-viewer";
import { caseAfter, caseHref, readWorklist, worklistParams } from "./worklist";
import {
  artifactName,
  canChangeDocuments,
  canRunAgain,
  parseRuleResults,
  readsDocument,
  readTemplates,
  valuesAnchor,
  caseStatusToGlyph,
  checksByPath,
  derivePipelineStages,
  documentLabel,
  documentNames,
  extractCrossModuleLinks,
  formatElapsedSeconds,
  formatFieldValue,
  inDocumentOrder,
  isExtractionStageKind,
  isUnconfirmed,
  locateValue,
  shownStatus,
  mergeIdpReportPayloads,
  newestApproval,
  newestCase,
  partlyReadDocuments,
  payloadReportIds,
  reviewableFields,
  statusToneClass,
  bundledInvoices,
  splitCases,
  unexpectedKinds,
} from "./helpers";
import { AddDocument } from "./add-document";
import { PayloadTable } from "./payload-table";
import { formatNumber } from "./field-value";
import { ReplaceDocument } from "./replace-document";
import { pathWords } from "./review-draft";
import { ReviewBar } from "./review-bar";
import { ColleagueNote, DecisionReceipt, DevActor, SentCorrections } from "./review-summary";
import { RuleResults } from "./rule-results";
import { SimilarCases } from "./similar-cases";
import { SplitCases } from "./split-cases";
import { useReview } from "./use-review";
import { WaitingReasons } from "./waiting-reasons";
import type { ApprovalTask, AuditChainVerification, AuditEventRecord, CaseRecord } from "./types";
import { useErrorMessage } from "@/lib/hooks/use-error-message";

function auditEventTone(action: string): "neutral" | "pass" | "warn" | "fail" {
  if (action.includes("approved") || action.includes("completed")) return "pass";
  if (action.includes("rejected") || action.includes("failed")) return "fail";
  if (action.includes("returned") || action.includes("override")) return "warn";
  return "neutral";
}

function AuditTrailTab({
  caseId,
  chainStatus,
}: {
  caseId: string;
  chainStatus: AuditChainVerification | null;
}) {
  const t = useTranslations("cases");
  const format = useFormatter();
  const { copied, copy } = useCopyToClipboard(1_500);
  const [copiedId, setCopiedId] = useState<string | null>(null);

  const auditQuery = useQuery({
    ...getListAuditEventsQueryOptions({ case_id: caseId, limit: 200 }),
    refetchOnReconnect: "always",
    retry: 1,
  });

  async function handleCopyEventHash(ev: AuditEventRecord) {
    const ok = await copy(ev.event_hash);
    if (ok) {
      setCopiedId(ev.id);
      toast.success(t("hashCopied"));
    } else {
      toast.error(t("copyFailed"));
    }
  }

  return (
    <div className="flex flex-col gap-4">
      {chainStatus ? (
        <output
          className={cn(
            "flex items-center gap-2 rounded-lg border px-3 py-2 text-xs font-medium",
            chainStatus.valid
              ? "border-pass/40 bg-pass-wash text-pass-ink"
              : "border-fail/40 bg-fail-wash text-fail-ink",
          )}
        >
          <StatusGlyph status={chainStatus.valid ? "passed" : "failed"} className="size-3.5" />
          <span>
            {chainStatus.valid
              ? t("auditChainValid", { count: chainStatus.checked_count })
              : t("auditChainBroken", { id: chainStatus.first_broken_id ?? "unknown" })}
          </span>
        </output>
      ) : null}

      {auditQuery.isLoading ? (
        <Skeleton.Lines count={5} />
      ) : auditQuery.isError ? (
        <p className="rounded-lg border border-line bg-raised p-4 text-xs text-ink-3">
          {t("auditTrailError")}
        </p>
      ) : !auditQuery.data || auditQuery.data.length === 0 ? (
        <p className="rounded-lg border border-dashed border-line bg-raised/50 p-6 text-center text-xs text-ink-3">
          {t("auditTrailEmpty")}
        </p>
      ) : (
        <Timeline aria-label={t("tabAuditTrail")}>
          {auditQuery.data.map((ev, idx) => (
            <TimelineItem
              key={ev.id}
              value={ev.id}
              status={idx === auditQuery.data.length - 1 ? "current" : "complete"}
            >
              <TimelineIndicator tone={auditEventTone(ev.action)} />
              <TimelineContent
                title={
                  <span className="flex flex-wrap items-center gap-1.5">
                    <span className="text-xs font-medium text-ink" title={ev.action}>
                      {t.has(`auditActions.${ev.action}` as "auditActions.case.created")
                        ? t(`auditActions.${ev.action}` as "auditActions.case.created")
                        : ev.action}
                    </span>
                    <span className="rounded bg-selected px-1.5 py-0.5 text-2xs font-medium text-ink-2">
                      {ev.module}
                    </span>
                  </span>
                }
                time={format.dateTime(new Date(ev.created_at), {
                  dateStyle: "short",
                  timeStyle: "medium",
                })}
                dateTime={ev.created_at}
                description={
                  <span className="text-xs text-ink-3 tabular-nums">
                    #{ev.seq} · <Person id={ev.actor_sub} />
                  </span>
                }
              >
                <div className="mt-1 flex flex-wrap items-center gap-1.5">
                  <Tooltip label={ev.event_hash}>
                    <code className="rounded border border-line bg-raised px-1.5 py-0.5 font-mono text-2xs text-ink-3">
                      sha256:{ev.event_hash.slice(0, 14)}…
                    </code>
                  </Tooltip>
                  <Button
                    type="button"
                    variant="ghost"
                    size="icon-xs"
                    aria-label={t("copyEventHash")}
                    onClick={() => void handleCopyEventHash(ev)}
                  >
                    {copied && copiedId === ev.id ? (
                      <Check className="text-pass-ink" />
                    ) : (
                      <Copy className="text-ink-3" />
                    )}
                  </Button>
                </div>
              </TimelineContent>
            </TimelineItem>
          ))}
        </Timeline>
      )}
    </div>
  );
}

const COLD_START_HINT_SECONDS = 20;
const LONG_WAIT_SECONDS = 10 * 60;

const STAGE_LABEL_KEYS = {
  fraud_pre_check: "stageKinds.fraud_pre_check",
  fraud_post_verify: "stageKinds.fraud_post_verify",
  fraud_scan: "stageKinds.fraud_scan",
  idp_documents: "stageKinds.idp_documents",
  published_idp_workflow: "stageKinds.published_idp_workflow",
  four_eyes_gate: "stageKinds.four_eyes_gate",
} as const;

function stageGlyph(state: "completed" | "failed" | "active" | "pending") {
  if (state === "completed") return "passed" as const;
  if (state === "failed") return "failed" as const;
  if (state === "active") return "running" as const;
  return "waiting" as const;
}

function PipelinePendingPane({
  run,
  hasError,
  refreshing,
  canCancel,
  cancelling,
  onRefresh,
  onCancel,
}: Readonly<{
  run?: PipelineRunResponse;
  hasError: boolean;
  refreshing: boolean;
  canCancel: boolean;
  cancelling: boolean;
  onRefresh: () => void;
  onCancel: () => void;
}>) {
  const t = useTranslations("cases");
  const [nowMs, setNowMs] = useState(() => Date.now());

  useEffect(() => {
    const timer = window.setInterval(() => setNowMs(Date.now()), 1_000);
    return () => window.clearInterval(timer);
  }, []);

  const stageLabel = (kind: string) =>
    kind in STAGE_LABEL_KEYS
      ? t(STAGE_LABEL_KEYS[kind as keyof typeof STAGE_LABEL_KEYS])
      : kind.replaceAll("_", " ");

  const stages = run ? derivePipelineStages(run) : [];
  const activeStage = stages.find((stage) => stage.state === "active");
  const activeKind = run?.current_stage_kind ?? activeStage?.kind ?? null;
  const startedIso = run?.stage_started_at ?? run?.created_at ?? null;
  const startedMs = startedIso ? Date.parse(startedIso) : Number.NaN;
  const elapsedSeconds = Number.isFinite(startedMs)
    ? Math.max(0, Math.floor((nowMs - startedMs) / 1_000))
    : null;
  const extracting = run?.status === "running" && isExtractionStageKind(activeKind);
  let waitHint: "pipelineColdStartHint" | "pipelineLongWaitHint" | null = null;
  if (extracting && elapsedSeconds !== null && elapsedSeconds >= COLD_START_HINT_SECONDS) {
    waitHint =
      elapsedSeconds >= LONG_WAIT_SECONDS ? "pipelineLongWaitHint" : "pipelineColdStartHint";
  }

  let heading = t("pipelineStatusLoading");
  if (run?.status === "queued") {
    heading = t("pipelineQueued");
  } else if (run?.status === "waiting_approval") {
    heading = t("pipelineWaitingReview");
  } else if (activeStage) {
    heading = t("pipelineStageProgress", {
      current: activeStage.index + 1,
      total: stages.length,
      stage: stageLabel(activeStage.kind),
    });
  } else if (activeKind) {
    heading = stageLabel(activeKind);
  }

  return (
    <div className="bg-ruled flex h-full min-h-64 flex-col items-center justify-center gap-4 p-8">
      <div className="flex w-full max-w-md flex-col gap-4 rounded-lg border border-line bg-panel p-5 shadow-panel">
        <div className="flex items-start justify-between gap-3">
          <div className="flex items-center gap-2.5">
            <StatusGlyph
              status={run?.status === "queued" ? "waiting" : "running"}
              className="size-4 shrink-0"
            />
            <div className="min-w-0">
              <output className="block text-[13px] font-medium text-ink">{heading}</output>
              {elapsedSeconds !== null ? (
                <p className="font-mono text-xs tabular-nums text-ink-3">
                  {t("pipelineElapsed", { elapsed: formatElapsedSeconds(elapsedSeconds) })}
                </p>
              ) : null}
            </div>
          </div>
          {run ? (
            <span className="shrink-0 rounded bg-selected px-1.5 py-0.5 font-mono text-2xs text-ink-2">
              {run.id.slice(0, 12)}
            </span>
          ) : null}
        </div>

        {stages.length > 0 ? (
          <ol className="divide-y divide-line overflow-hidden rounded-md border border-line bg-raised/60">
            {stages.map((stage) => (
              <li
                key={`${stage.index}-${stage.kind}`}
                className="flex items-center justify-between gap-2 px-3 py-2 text-xs"
              >
                <span className="flex min-w-0 items-center gap-2">
                  <StatusGlyph status={stageGlyph(stage.state)} className="size-3.5 shrink-0" />
                  <span
                    className={cn(
                      "truncate",
                      stage.state === "active"
                        ? "font-medium text-ink"
                        : stage.state === "completed"
                          ? "text-ink-2"
                          : "text-ink-3",
                    )}
                  >
                    {stage.index + 1}. {stageLabel(stage.kind)}
                  </span>
                </span>
                <span className="shrink-0 font-mono text-2xs text-ink-3">
                  {t(`stageStates.${stage.state}`)}
                </span>
              </li>
            ))}
          </ol>
        ) : null}

        {waitHint ? (
          <p className="rounded-md border border-warn/40 bg-warn-wash px-3 py-2 text-xs text-warn-ink">
            {t(waitHint)}
          </p>
        ) : (
          <p className="text-xs text-ink-3">{t("pipelineReviewPending")}</p>
        )}

        {hasError ? (
          <output className="text-xs text-fail-ink">{t("pipelineStatusError")}</output>
        ) : null}

        {hasError || run ? (
          <div className="flex flex-wrap items-center gap-2">
            <Button
              type="button"
              variant="secondary"
              size="sm"
              disabled={refreshing}
              onClick={onRefresh}
            >
              <RefreshCw className={cn("size-3.5", refreshing && "animate-spin")} aria-hidden />
              <span>{t("refreshStatus")}</span>
            </Button>
            {canCancel && run && !run.finished_at ? (
              <Button
                type="button"
                variant="ghost"
                size="sm"
                disabled={cancelling}
                onClick={onCancel}
              >
                <span>{cancelling ? t("cancellingRun") : t("cancelRun")}</span>
              </Button>
            ) : null}
          </div>
        ) : null}
      </div>
    </div>
  );
}

type CaseTab = "payload" | "audit";

/** The documents a browser can show. */
const VIEWABLE = ["application/pdf", "image/png", "image/jpeg", "image/webp"];

export function CaseInspector({
  initialCase,
  initialApproval,
  pipelineId,
  list = "",
  oidcEnabled,
}: {
  initialCase: CaseRecord;
  initialApproval: ApprovalTask | null;
  pipelineId?: string;
  /** The address of the filtered list it was opened from. */
  list?: string;
  oidcEnabled: boolean;
}) {
  const t = useTranslations("cases");
  const tCommon = useTranslations("common");
  const errorMessage = useErrorMessage();
  const router = useRouter();
  const locale = useLocale();
  const format = useFormatter();
  const dossier = useRef<HTMLElement>(null);
  const viewer = useRef<HTMLDivElement>(null);
  const queryClient = useQueryClient();
  const isDesktop = useMediaQuery("(min-width: 1024px)");

  const [localApproval, setLocalApproval] = useState<ApprovalTask | null>(initialApproval);
  const [tab, setTab] = useState<CaseTab>("payload");
  const [pickedValue, setPickedValue] = useState<{ path: string; seq: number } | null>(null);
  const [rawJsonOpen, setRawJsonOpen] = useState(false);
  const [creating, setCreating] = useState(false);
  const [cancelling, setCancelling] = useState(false);
  const [rerunning, setRerunning] = useState(false);
  const access = use(AccessProvider);
  const canOpenCheckpoint = Boolean(access.subject) && access.permissions.includes("approval:make");
  const canCancelPipeline = Boolean(access.subject) && access.permissions.includes("case:write");
  const canVerifyChain = useCan("audit:verify");
  const canDelete = useCan("case:delete");
  const [deleting, setDeleting] = useState(false);
  const [verifying, setVerifying] = useState(false);
  const [chainStatus, setChainStatus] = useState<AuditChainVerification | null>(null);

  const listQuery = useQuery({
    ...getListCasesQueryOptions(worklistParams(readWorklist(new URLSearchParams(list)))),
    enabled: list !== "",
  });
  const nextCase = caseAfter(listQuery.data?.items ?? [], initialCase.id);
  const listHref = list ? `/cases?${list}` : "/cases";

  const caseQuery = useQuery({
    ...getGetCaseQueryOptions(initialCase.id),
    initialData: initialCase,
    refetchOnReconnect: "always",
    retry: (failures, error) => failures < 3 && isTransientApiError(error),
  });

  const pipelineQuery = useQuery({
    queryKey: ["case-pipeline", initialCase.id, pipelineId],
    queryFn: pipelineId
      ? ({ signal }) => fetchCasePipeline(pipelineId, initialCase.id, signal)
      : skipToken,
    staleTime: 0,
    refetchOnReconnect: "always",
    retry: (failures, error) => failures < 3 && isTransientApiError(error),
    refetchInterval: (query) => casePipelinePollInterval(query.state),
  });

  const trackedApprovalId = localApproval?.id ?? initialApproval?.id ?? "";
  const approvalQuery = useQuery({
    ...getGetApprovalQueryOptions(trackedApprovalId),
    enabled: !pipelineId && trackedApprovalId !== "",
    initialData: localApproval ?? initialApproval ?? undefined,
    refetchOnReconnect: "always",
    retry: (failures, error) => failures < 3 && isTransientApiError(error),
  });

  const caseRecord = newestCase(caseQuery.data ?? initialCase, pipelineQuery.data?.caseRecord);
  const pipelineRun = pipelineQuery.data?.run;
  // A case run again keeps its earlier reviews and reports; the screen shows the current run's.
  const ofThisRun = <T extends { created_at: string }>(item: T | null | undefined) =>
    item && (!pipelineRun || item.created_at >= pipelineRun.created_at) ? item : null;
  const approval = newestApproval(
    ofThisRun(initialApproval),
    ofThisRun(approvalQuery.data),
    ofThisRun(localApproval),
    pipelineQuery.data?.checkpoint,
  );
  const waitingForPipeline = Boolean(pipelineId && !pipelineRun?.finished_at);
  const failedPipeline = pipelineRun?.status === "failed" ? pipelineRun : null;

  const reviewPayload = approval?.payload_snapshot;
  const idpReportIds = payloadReportIds(
    reviewPayload,
    (caseRecord.artifacts ?? [])
      .filter((art) => art.module === "idp" && art.kind === "json_report" && ofThisRun(art))
      .map((art) => art.id),
  );
  const hasInputPayload = Object.keys(caseRecord.input_payload ?? {}).length > 0;
  const showsExtracted = !approval && !hasInputPayload;
  const shouldFetchReports = (approval || showsExtracted) && idpReportIds.length > 0;
  const reportsQuery = useQuery({
    queryKey: ["case-idp-reports", caseRecord.id, idpReportIds],
    queryFn: shouldFetchReports
      ? ({ signal }) => fetchCaseIdpReports(caseRecord.id, idpReportIds, signal)
      : skipToken,
    staleTime: Number.POSITIVE_INFINITY,
    retry: (failures, error) => failures < 2 && isTransientApiError(error),
  });

  const reports = (reportsQuery.data?.reports ?? []).map(({ id, report }) => ({
    id,
    report,
    documentId: caseRecord.artifacts.find((art) => art.id === id)?.source_artifact_id,
  }));
  const extracted = mergeIdpReportPayloads(reports);

  let activePayload = caseRecord.input_payload;
  if (reviewPayload) {
    activePayload = reviewPayload;
  } else if (showsExtracted) {
    activePayload = extracted.payload;
  }
  const extractedMarkdowns = extracted.markdowns;
  // A list is shown by its items; the drawer also offers it whole.
  const rows = inDocumentOrder(
    reviewableFields(activePayload).filter(
      ({ value }) => !Array.isArray(value) || value.length === 0,
    ),
    activePayload,
    idpReportIds,
    reports,
  );
  const checks = checksByPath(activePayload, idpReportIds, reports);
  const places = checksByPath(activePayload, idpReportIds, reports, true);
  const names = documentNames(checks);
  const kinds = useMessages().documentKinds;
  const documents = caseRecord.artifacts.filter(
    (art) =>
      art.kind === "source_document" &&
      VIEWABLE.includes(art.mime_type) &&
      (!art.superseded_by || (pipelineRun && readsDocument(pipelineRun, art.id))),
  );
  const canRerun = Boolean(
    canCancelPipeline && pipelineRun && canRunAgain(pipelineRun, caseRecord, approval),
  );
  const canChangeFiles = Boolean(
    canCancelPipeline && pipelineRun && canChangeDocuments(pipelineRun, caseRecord, approval),
  );
  const templates = pipelineRun ? readTemplates(pipelineRun) : [];
  const locatedPath =
    pickedValue?.path ?? rows.find(({ path }) => isUnconfirmed(checks.get(path)))?.path;
  const locatedValue = rows.find(({ path }) => path === locatedPath)?.value;
  const location = locateValue(places, locatedPath);
  const target =
    location && locatedPath
      ? {
          ...location,
          pick: `${locatedPath}#${pickedValue?.seq ?? 0}`,
          name: pathWords(locatedPath, (number) => t("lineNumber", { number })),
          corrected: !checks.has(locatedPath),
          value:
            typeof locatedValue === "number"
              ? formatNumber(format, locatedValue)
              : formatFieldValue(locatedValue),
        }
      : null;
  const crossLinks = extractCrossModuleLinks(caseRecord.input_payload, reviewPayload);

  const review = useReview({
    approval,
    run: pipelineRun,
    checks,
    caseRef: caseRecord.external_ref || caseRecord.id,
    oidcEnabled,
    onUpdated: handleApprovalUpdated,
  });
  const editing = review.guard.canMake ? review : null;

  function handleEdit(path: string) {
    setPickedValue((prev) => ({ path, seq: (prev?.seq ?? 0) + 1 }));
  }

  function handleLocate(path: string) {
    handleEdit(path);
    if (!isDesktop) viewer.current?.scrollIntoView();
  }

  function handleApprovalUpdated(next: ApprovalTask) {
    setLocalApproval(next);
    dossier.current?.scrollTo({ top: 0 });
    void queryClient.invalidateQueries({ queryKey: getGetCaseQueryKey(initialCase.id) });
    void queryClient.invalidateQueries({ queryKey: getGetApprovalQueryKey(next.id) });
    void queryClient.invalidateQueries({ queryKey: getListAuditEventsQueryKey() });
    void queryClient.invalidateQueries({ queryKey: ["case-pipeline", initialCase.id] });
    void queryClient.invalidateQueries({ queryKey: getListCasesQueryKey() });
    void queryClient.invalidateQueries({ queryKey: getGetPlatformSummaryQueryKey() });
  }

  async function handleOpenCheckpoint() {
    setCreating(true);
    try {
      const created = await createApproval({
        case_id: initialCase.id,
        stage_name: "four_eyes_gate",
        payload_snapshot: activePayload,
      });
      const fetched = await getApproval(created.id);
      handleApprovalUpdated(fetched);
      toast.success(t("checkpointOpened"));
    } catch (err) {
      toast.error(errorMessage(err, t("actionFailed")));
    } finally {
      setCreating(false);
    }
  }

  async function handleCancelPipeline() {
    if (!pipelineRun || pipelineRun.finished_at) return;
    setCancelling(true);
    try {
      await cancelPipeline(pipelineRun.id);
      toast.success(t("pipelineCancelled"));
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: ["case-pipeline", initialCase.id] }),
        queryClient.invalidateQueries({ queryKey: getGetCaseQueryKey(initialCase.id) }),
        queryClient.invalidateQueries({ queryKey: getListCasesQueryKey() }),
        queryClient.invalidateQueries({ queryKey: getGetPlatformSummaryQueryKey() }),
      ]);
    } catch (err) {
      toast.error(errorMessage(err, t("actionFailed")));
    } finally {
      setCancelling(false);
    }
  }

  async function handleRunAgain(
    change?: { files: File[] } & ({ replaces: string[] } | { adds: string[] }),
  ) {
    if (!pipelineRun) return;
    setRerunning(true);
    try {
      // A run that waits for a person is stopped first. Asked twice, Core stops it once.
      if (!pipelineRun.finished_at) await cancelPipeline(pipelineRun.id);
      const next = await rerunPipeline(pipelineRun.id, change);
      setTab("payload");
      setPickedValue(null);
      void queryClient.invalidateQueries({ queryKey: getGetCaseQueryKey(initialCase.id) });
      void queryClient.invalidateQueries({ queryKey: getListCasesQueryKey() });
      void queryClient.invalidateQueries({ queryKey: getGetPlatformSummaryQueryKey() });
      router.replace(
        `/cases/${encodeURIComponent(next.case_id)}?${new URLSearchParams({ pipelineId: next.id, ...(list && { list }) })}`,
      );
      const started = change && "adds" in change ? "addDocumentStarted" : "replaceStarted";
      toast.success(t(change ? started : "runAgainStarted"));
    } catch (err) {
      toast.error(errorMessage(err, t("actionFailed")));
    } finally {
      setRerunning(false);
    }
  }

  function kindName(kind: string) {
    return Object.hasOwn(kinds, kind) ? kinds[kind as keyof typeof kinds] : kinds.other;
  }

  function fileName(documentId: string | null | undefined) {
    const document = documents.find(({ id }) => id === documentId);
    return document ? artifactName(document) : t("viewerTitle");
  }

  function renderReplace(art: CaseRecord["artifacts"][number]) {
    if (!canChangeFiles || art.superseded_by) return null;
    const name = names.get(art.id);
    return (
      <ReplaceDocument
        name={
          name ? documentLabel(name) : t("viewerDocument", { number: documents.indexOf(art) + 1 })
        }
        disabled={rerunning}
        onReplace={(file) => handleRunAgain({ files: [file], replaces: [art.id] })}
      />
    );
  }

  function handleOpenDocument(id: string) {
    const name = names.get(id);
    // Below the document, its values would scroll it out of view.
    if (name && isDesktop) document.getElementById(valuesAnchor(name))?.scrollIntoView();
  }

  async function handleDelete() {
    const confirmed = await confirmAction({
      title: t("deleteTitle", { name: caseDisplayTitle }),
      description: t(waitingForPipeline ? "deleteHintRunning" : "deleteHint"),
      confirmLabel: t("deleteCase"),
      cancelLabel: tCommon("cancel"),
      danger: true,
    });
    if (!confirmed) return;
    setDeleting(true);
    try {
      await deleteCase(initialCase.id);
    } catch (err) {
      toast.error(errorMessage(err, t("actionFailed")));
      setDeleting(false);
      return;
    }
    toast.success(t("caseDeleted"));
    void queryClient.invalidateQueries({ queryKey: getListCasesQueryKey() });
    void queryClient.invalidateQueries({ queryKey: getGetPlatformSummaryQueryKey() });
    router.replace(listHref);
  }

  async function handleVerifyChain() {
    setVerifying(true);
    try {
      const result = await verifyAuditChain();
      setChainStatus(result);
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

  const effectiveStatus = shownStatus({
    status: caseRecord.status,
    approval_status: approval?.status ?? null,
  });
  const overrides = approval?.overrides ?? [];
  const caseDisplayTitle = caseRecord.external_ref || caseRecord.id;

  const split = pipelineRun ? splitCases(pipelineRun) : { cases: [], whole: false };

  let payloadSection = null;
  if (showsExtracted && reportsQuery.isLoading) {
    payloadSection = (
      <div className="overflow-hidden rounded-lg border border-line bg-panel p-4 shadow-panel">
        <Skeleton.Lines count={4} />
      </div>
    );
  } else if (rows.length > 0) {
    payloadSection = (
      <PayloadTable
        rows={rows}
        checks={checks}
        overrides={overrides}
        review={editing}
        locatedPath={documents.length > 0 ? locatedPath : null}
        onLocate={documents.length > 0 ? handleLocate : undefined}
        onEdit={handleEdit}
      />
    );
  } else if (extractedMarkdowns.length === 0 && !split.whole) {
    payloadSection = (
      <div className="overflow-hidden rounded-lg border border-line bg-panel shadow-panel">
        <p className="p-6 text-center text-xs text-ink-3">{t("emptyPayloadTable")}</p>
      </div>
    );
  }

  let statusPane = null;
  if (!approval && waitingForPipeline) {
    statusPane = (
      <PipelinePendingPane
        run={pipelineRun}
        hasError={pipelineQuery.isError}
        refreshing={pipelineQuery.isFetching || caseQuery.isFetching}
        canCancel={canCancelPipeline}
        cancelling={cancelling}
        onRefresh={() => {
          void Promise.all([pipelineQuery.refetch(), caseQuery.refetch()]);
        }}
        onCancel={() => void handleCancelPipeline()}
      />
    );
  } else if (!approval && failedPipeline) {
    statusPane = (
      <div className="bg-ruled flex h-full min-h-64 flex-col items-center justify-center gap-3 p-8 text-center">
        <StatusGlyph status="failed" className="size-5" />
        <p className="max-w-sm text-[13px] font-medium text-ink">
          {t(`runErrors.${failedPipeline.error_code ?? "failed"}.title`)}
        </p>
        <p className="max-w-sm text-xs text-ink-2">
          {t(`runErrors.${failedPipeline.error_code ?? "failed"}.hint`)}
        </p>
        {failedPipeline.error ? (
          <p className="max-w-md break-words font-mono text-2xs text-ink-3">
            {failedPipeline.error}
          </p>
        ) : null}
        {canOpenCheckpoint ? (
          <Button
            variant="secondary"
            size="sm"
            disabled={creating}
            onClick={() => void handleOpenCheckpoint()}
          >
            <ShieldCheck className="size-3.5" aria-hidden />
            <span>{t("openCheckpoint")}</span>
          </Button>
        ) : null}
      </div>
    );
  } else if (!approval && documents.length === 0) {
    statusPane = (
      <div className="bg-ruled flex h-full min-h-64 flex-col items-center justify-center gap-3 p-8 text-center">
        <p className="max-w-sm text-[13px] font-medium text-ink">
          {t(pipelineRun?.status === "rejected" ? "rejectedByRuleTitle" : "noCheckpointTitle")}
        </p>
        <p className="max-w-sm text-xs text-ink-3">
          {t(canOpenCheckpoint ? "noCheckpoint" : "noCheckpointReadOnly")}
        </p>
        {canOpenCheckpoint ? (
          <Button
            variant="primary"
            size="sm"
            disabled={creating}
            onClick={() => void handleOpenCheckpoint()}
          >
            <ShieldCheck className="size-3.5" aria-hidden />
            <span>{t("openCheckpoint")}</span>
          </Button>
        ) : null}
      </div>
    );
  }

  const decided = approval?.status === "approved" || approval?.status === "rejected";
  const [fraudLink] = extractCrossModuleLinks(approval?.payload_snapshot);
  const reviewed = review.ruleResults ?? approval?.rule_results;
  const otherKinds = unexpectedKinds(reports).map(({ documentId, kind }) =>
    t("otherKind", { file: fileName(documentId), kind: kindName(kind) }),
  );
  const bundles = split.whole
    ? []
    : bundledInvoices(reports).map(({ documentId }) =>
        t(split.cases.length > 0 ? "severalInvoicesPartly" : "severalInvoices", {
          file: fileName(documentId),
        }),
      );
  const unread = partlyReadDocuments(reports).map(({ read, total }) =>
    t("pagesNotRead", { read, total }),
  );
  const waitsForSomeone = approval !== null && !decided;
  const waitsFor = (kind: string) =>
    waitsForSomeone && caseRecord.waiting_for.some((reason) => reason.kind === kind);
  // Said once: with the reasons a person is needed, or above the values.
  const warnings = [
    ...(waitsFor("other_document") ? [] : otherKinds),
    ...(waitsFor("several_invoices") ? [] : bundles),
    ...(waitsFor("pages_not_read") ? [] : unread),
  ];

  const dossierPane = (
    <div className="relative flex flex-col bg-canvas/35 lg:h-full">
      <section
        ref={dossier}
        aria-label={t("tabStructuredPayload")}
        className="flex min-h-0 flex-1 flex-col gap-4 p-5 lg:overflow-y-auto"
      >
        {approval && decided ? <DecisionReceipt approval={approval} /> : null}
        {waitsForSomeone ? (
          <WaitingReasons
            reasons={caseRecord.waiting_for}
            details={{
              other_document: otherKinds,
              several_invoices: bundles,
              pages_not_read: unread,
            }}
            fraudAnalysisId={fraudLink?.id ?? null}
          />
        ) : null}
        {approval ? <ColleagueNote approval={approval} /> : null}
        <SentCorrections
          overrides={overrides}
          onLocate={documents.length > 0 ? handleLocate : undefined}
        />
        {documents.length > 0 && statusPane ? (
          <div className="shrink-0 overflow-hidden rounded-lg border border-line">{statusPane}</div>
        ) : null}
        {pipelineRun ? (
          <RuleResults
            caseId={caseRecord.id}
            run={pipelineRun}
            corrected={overrides.length > 0 || review.corrections.length > 0}
            reviewed={reviewed ? parseRuleResults({ results: reviewed }) : null}
            checking={review.checking}
          />
        ) : null}
        <Tabs
          value={tab}
          onValueChange={(next) => {
            if (next === "payload" || next === "audit") setTab(next);
          }}
        >
          <div className="flex flex-wrap items-center justify-between gap-2">
            <TabsList variant="segmented">
              <TabsTab value="payload">{t("tabStructuredPayload")}</TabsTab>
              <TabsTab value="audit">{t("tabAuditTrail")}</TabsTab>
            </TabsList>
            <span className="font-mono text-xs tabular-nums text-ink-3">
              {t("fieldCount", { count: rows.length })}
            </span>
          </div>

          <TabsPanel value="payload" className="pt-4">
            <div className="flex flex-col gap-4">
              {crossLinks.length > 0 ? (
                <div className="flex flex-wrap items-center gap-2 rounded-lg border border-line bg-panel px-3 py-2">
                  <span className="eyebrow text-ink-2">{t("linkedRecords")}</span>
                  {crossLinks.map((link) => (
                    <Button
                      key={`${link.kind}-${link.id}`}
                      variant="secondary"
                      size="xs"
                      render={<Link href={link.href} />}
                    >
                      <span>
                        {link.kind === "fraud" ? t("openFraudAnalysis") : t("openIdpAudit")} ·{" "}
                        {link.id.slice(0, 10)}
                      </span>
                      <ExternalLink className="size-3" aria-hidden />
                    </Button>
                  ))}
                </div>
              ) : null}

              {reportsQuery.data?.failed ? (
                <output className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-warn/40 bg-warn-wash px-3 py-2 text-xs text-warn-ink">
                  {t("checksLoadFailed")}
                  <Button
                    type="button"
                    variant="secondary"
                    size="xs"
                    disabled={reportsQuery.isFetching}
                    onClick={() => void reportsQuery.refetch()}
                  >
                    {t("retry")}
                  </Button>
                </output>
              ) : null}

              <SimilarCases caseRecord={caseRecord} />
              <SplitCases {...split} />
              {warnings.map((text) => (
                <output
                  key={text}
                  className="rounded-lg border border-warn/40 bg-warn-wash px-3 py-2 text-xs text-warn-ink"
                >
                  {text}
                </output>
              ))}

              {payloadSection}

              {extractedMarkdowns.length > 0 ? (
                <div className="flex flex-col gap-2">
                  <h3 className="eyebrow text-ink-2">{t("extractedMarkdownTitle")}</h3>
                  {extractedMarkdowns.map((entry) => (
                    <pre
                      key={entry.id}
                      dir="auto"
                      className="max-h-96 overflow-auto whitespace-pre-wrap rounded-lg border border-line bg-panel p-3.5 font-mono text-xs leading-relaxed text-ink"
                    >
                      {entry.text}
                    </pre>
                  ))}
                </div>
              ) : null}

              {(caseRecord.artifacts ?? []).length > 0 ? (
                <div className="flex flex-col gap-2">
                  <h3 className="eyebrow text-ink-2">
                    {t("artifactsTitle", { count: (caseRecord.artifacts ?? []).length })}
                  </h3>
                  <ul className="divide-y divide-line overflow-hidden rounded-lg border border-line bg-panel">
                    {(caseRecord.artifacts ?? []).map((art) => (
                      <li
                        key={art.id}
                        className="flex flex-wrap items-center justify-between gap-2 px-3.5 py-2 text-xs"
                      >
                        <span className="flex min-w-0 items-center gap-2">
                          <Paperclip className="size-3.5 shrink-0 text-ink-3" aria-hidden />
                          <a
                            href={`/api/core${getDownloadCaseArtifactUrl(caseRecord.id, art.id)}`}
                            download={artifactName(art)}
                            className="truncate font-medium text-ink underline-offset-2 hover:underline"
                          >
                            {artifactName(art)}
                          </a>
                          <span className="shrink-0 rounded bg-selected px-1.5 py-0.5 text-2xs font-medium text-ink-2">
                            {art.superseded_by
                              ? t("documentReplaced")
                              : t(`artifactKinds.${art.kind}`)}
                          </span>
                        </span>
                        <span className="flex items-center gap-2 font-mono text-ink-3 tabular-nums">
                          <span>{formatBytes(art.byte_size, locale)}</span>
                          <span>·</span>
                          <span>{art.sha256.slice(0, 10)}…</span>
                        </span>
                      </li>
                    ))}
                  </ul>
                </div>
              ) : null}

              <Collapsible open={rawJsonOpen} onOpenChange={setRawJsonOpen}>
                <CollapsibleTrigger className="text-xs text-ink-3 hover:text-ink">
                  <ChevronDown
                    className={cn(
                      "size-3.5 transition-transform duration-150",
                      rawJsonOpen && "rotate-180",
                    )}
                    aria-hidden
                  />
                  <span>{t("rawJsonToggle")}</span>
                </CollapsibleTrigger>
                <CollapsibleContent className="pt-2">
                  <pre className="max-h-80 overflow-auto rounded-lg border border-line bg-panel p-3 font-mono text-xs text-ink">
                    {JSON.stringify(activePayload, null, 2)}
                  </pre>
                </CollapsibleContent>
              </Collapsible>
            </div>
          </TabsPanel>

          <TabsPanel value="audit" className="pt-4">
            <AuditTrailTab caseId={initialCase.id} chainStatus={chainStatus} />
          </TabsPanel>
        </Tabs>
        {approval && !oidcEnabled ? <DevActor review={review} subject={access.subject} /> : null}
      </section>
      <ReviewBar review={review} nextHref={nextCase ? caseHref(nextCase, list) : null} />
    </div>
  );

  // Two panes: the document with everything else beside it, or the values and the review.
  const panes =
    documents.length > 0
      ? {
          id: "repody-case-document",
          first: (
            <DocumentViewer
              caseId={caseRecord.id}
              documents={documents}
              names={names}
              target={target}
              renderAction={renderReplace}
              addAction={
                canChangeFiles && templates.length > 0 ? (
                  <AddDocument
                    templates={templates}
                    disabled={rerunning}
                    onAdd={(file, templateId) =>
                      handleRunAgain({ files: [file], adds: [templateId] })
                    }
                  />
                ) : null
              }
              onOpen={handleOpenDocument}
            />
          ),
          second: dossierPane,
        }
      : { id: "repody-case-inspector", first: dossierPane, second: statusPane };

  return (
    <Page
      trail={<Crumb href={listHref}>{t("title")}</Crumb>}
      title={caseDisplayTitle}
      description={<span className="font-mono">{initialCase.id}</span>}
      bleed
      className="relative"
      status={
        <span
          className={cn(
            "inline-flex items-center gap-1.5 rounded-full border px-2.5 py-0.5 text-xs font-medium",
            statusToneClass(effectiveStatus),
          )}
        >
          <StatusGlyph status={caseStatusToGlyph(effectiveStatus)} className="size-3" />
          <span>{t(`statusLabels.${effectiveStatus}`)}</span>
        </span>
      }
      actions={
        <>
          {nextCase ? (
            <Button
              variant="secondary"
              size="sm"
              render={<AppLink href={caseHref(nextCase, list)} />}
            >
              <span>{t("nextCase")}</span>
              <ChevronRight className="size-3.5" aria-hidden />
            </Button>
          ) : null}
          {canDelete ? (
            <Button
              variant="ghost"
              size="sm"
              disabled={deleting}
              onClick={() => void handleDelete()}
            >
              <Trash2 className="size-3.5 text-fail-ink" aria-hidden />
              <span>{deleting ? t("deletingCase") : t("deleteCase")}</span>
            </Button>
          ) : null}
          {canVerifyChain ? (
            <Button
              variant="secondary"
              size="sm"
              disabled={verifying}
              onClick={() => void handleVerifyChain()}
            >
              <ShieldCheck className="size-3.5 text-pass-ink" aria-hidden />
              <span>{t("verifyAuditChain")}</span>
            </Button>
          ) : null}
          {canRerun ? (
            <Button
              variant="secondary"
              size="sm"
              disabled={rerunning}
              onClick={() => void handleRunAgain()}
            >
              <RotateCcw className={cn("size-3.5", rerunning && "animate-spin")} aria-hidden />
              <span>{t("runAgain")}</span>
            </Button>
          ) : null}
          {canOpenCheckpoint && !approval && !waitingForPipeline ? (
            <Button
              variant="primary"
              size="sm"
              disabled={creating}
              onClick={() => void handleOpenCheckpoint()}
            >
              <ShieldCheck className="size-3.5" aria-hidden />
              <span>{t("openCheckpoint")}</span>
            </Button>
          ) : null}
        </>
      }
    >
      {isDesktop ? (
        <div className="absolute inset-0">
          {panes.second ? (
            <ResizableGroup orientation="horizontal" autoSaveId={panes.id}>
              <ResizablePanel id="case-dossier" defaultSize={48} minSize={30}>
                {panes.first}
              </ResizablePanel>
              <ResizableHandle withHandle aria-label={t("resizePanels")} />
              <ResizablePanel id="case-governance" defaultSize={52} minSize={32}>
                {panes.second}
              </ResizablePanel>
            </ResizableGroup>
          ) : (
            panes.first
          )}
        </div>
      ) : (
        <div className="flex flex-col divide-y divide-line">
          {documents.length > 0 ? (
            <div ref={viewer} className="h-[60dvh]">
              {panes.first}
            </div>
          ) : (
            panes.first
          )}
          {panes.second}
        </div>
      )}
    </Page>
  );
}
