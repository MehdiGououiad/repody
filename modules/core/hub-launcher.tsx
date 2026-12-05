"use client";

import { useQuery } from "@tanstack/react-query";
import { toast } from "@ui-sdk/react/toast";
import { ArrowRight, Plus, ShieldCheck } from "lucide-react";
import Link from "next/link";
import { useFormatter, useTranslations } from "next-intl";
import { useCallback, useState } from "react";
import { useCan, useCanCreateWorkflow } from "@/components/auth/access-context";
import { CardHeader, card } from "@/components/dashboard/insights";
import { Page, Section } from "@/components/layout/page";
import { AnimatedNumber } from "@/components/shared/animated-number";
import { Figure } from "@/components/shared/figure";
import { Button } from "@/components/ui/button";
import { StatusGlyph } from "@/components/ui/status-glyph";
import { browserFetch } from "@/lib/api/browser";
import { reviewCount } from "@/lib/audits/review";
import type { Dashboard } from "@/lib/types";
import { cn } from "@/lib/utils";
import { useEntitlements, useHasCore, useHasModule } from "./entitlement-context";
import { hasLegacyIdp, idpWorkspacePath } from "./entitlements";
import {
  type CoreAuditChainVerification,
  type FraudAnalysesResponse,
  fetchFraudAnalyses,
  fetchPlatformSummary,
  type PlatformSummary,
  verifyCoreAuditChain,
} from "./platform-queries";

const HUB_REFRESH_MS = 15_000;

type ServiceResult<T> = { ok: true; data: T } | { ok: false; data: null };

type HubSnapshot = {
  idp: ServiceResult<Dashboard | null> | null;
  fraud: ServiceResult<FraudAnalysesResponse> | null;
  core: ServiceResult<PlatformSummary> | null;
};

async function fetchIdpDashboard(): Promise<Dashboard> {
  const { data, response } = await browserFetch.GET("/v1/dashboard");
  if (!response.ok || !data) {
    throw new Error(`HTTP ${response.status}`);
  }
  return data;
}

async function fetchIdpLive(): Promise<null> {
  const response = await fetch("/api/v1/healthz/live", { cache: "no-store" });
  if (!response.ok) {
    throw new Error(`HTTP ${response.status}`);
  }
  return null;
}

function settled<T>(result: PromiseSettledResult<T> | undefined): ServiceResult<T> | null {
  if (!result) return null;
  if (result.status === "fulfilled") return { ok: true, data: result.value };
  return { ok: false, data: null };
}

async function fetchHubSnapshot(opts: {
  idp: boolean;
  idpMetrics: boolean;
  fraud: boolean;
  core: boolean;
}): Promise<HubSnapshot> {
  const tasks: Array<Promise<unknown>> = [];
  const slots: Array<"idp" | "fraud" | "core"> = [];
  if (opts.idp) {
    slots.push("idp");
    tasks.push(opts.idpMetrics ? fetchIdpDashboard() : fetchIdpLive());
  }
  if (opts.fraud) {
    slots.push("fraud");
    tasks.push(fetchFraudAnalyses(1));
  }
  if (opts.core) {
    slots.push("core");
    tasks.push(fetchPlatformSummary());
  }
  const results = await Promise.allSettled(tasks);
  const bySlot: Partial<Record<"idp" | "fraud" | "core", PromiseSettledResult<unknown>>> = {};
  for (const [idx, slot] of slots.entries()) {
    bySlot[slot] = results[idx];
  }
  return {
    idp: settled(bySlot.idp as PromiseSettledResult<Dashboard | null> | undefined),
    fraud: settled(bySlot.fraud as PromiseSettledResult<FraudAnalysesResponse> | undefined),
    core: settled(bySlot.core as PromiseSettledResult<PlatformSummary> | undefined),
  };
}

function kpiGridClass(count: number): string {
  if (count <= 2) {
    return "grid-cols-1 sm:grid-cols-2 sm:divide-x divide-line max-sm:divide-y";
  }
  if (count <= 4) {
    return "grid-cols-2 md:grid-cols-4 [&>*]:border-line max-md:[&>*:nth-child(odd)]:border-e md:[&>*:not(:last-child)]:border-e max-md:[&>*:nth-child(-n+2)]:border-b";
  }
  return "grid-cols-2 md:grid-cols-3 xl:grid-cols-6 [&>*]:border-line max-md:[&>*:nth-child(odd)]:border-e md:max-xl:[&>*:not(:nth-child(3n))]:border-e xl:[&>*:not(:last-child)]:border-e max-xl:[&>*]:border-b max-md:[&>*:nth-last-child(-n+2)]:border-b-0 md:max-xl:[&>*:nth-last-child(-n+3)]:border-b-0";
}

function MetricPill({
  label,
  value,
  tone,
}: {
  label: string;
  value: React.ReactNode;
  tone?: "neutral" | "warn" | "fail" | "pass";
}) {
  return (
    <div className="flex items-baseline gap-1.5 text-xs">
      <span className="text-ink-3">{label}</span>
      <span
        className={cn(
          "font-semibold tabular-nums",
          tone === "fail" && "text-fail-ink",
          tone === "warn" && "text-warn-ink",
          tone === "pass" && "text-pass-ink",
          (!tone || tone === "neutral") && "text-ink",
        )}
      >
        {value}
      </span>
    </div>
  );
}

/** Live sovereign command hub presenting licensed modules, real-time KPIs, and orchestration actions. */
export function HubLauncher() {
  const entitlements = useEntitlements();
  const hasIdp = useHasModule("idp");
  const hasFraud = useHasModule("fraud");
  const hasCore = useHasCore();
  const canReadMetrics = useCan("metrics:read");
  const canWriteWorkflow = useCanCreateWorkflow();
  const legacyIdp = hasLegacyIdp(entitlements);
  const canVerifyAudit = useCan("clients:manage");
  const t = useTranslations("workspaces");
  const format = useFormatter();

  const [verifying, setVerifying] = useState(false);
  const [chainResult, setChainResult] = useState<CoreAuditChainVerification | null>(null);

  const queryIdp = legacyIdp && canReadMetrics;
  const kpiCount = (queryIdp ? 2 : 0) + (hasFraud ? 2 : 0) + (hasCore ? 2 : 0);
  const { data: snapshot } = useQuery({
    queryKey: ["hub", "snapshot", legacyIdp, queryIdp, hasFraud, hasCore],
    queryFn: () =>
      fetchHubSnapshot({ idp: legacyIdp, idpMetrics: queryIdp, fraud: hasFraud, core: hasCore }),
    refetchInterval: (query) => (query.state.status === "error" ? false : HUB_REFRESH_MS),
    retry: false,
  });

  const integer = useCallback((value: number) => format.number(Math.round(value)), [format]);

  const idpOnline = snapshot?.idp?.ok ?? false;
  const idpData = snapshot?.idp?.ok ? snapshot.idp.data : null;
  const idpRuns7d = idpData?.kpis.find((kpi) => kpi.id === "auditsWeek")?.value ?? 0;
  const idpToReview = idpData ? reviewCount(idpData.performanceSeries) : 0;
  const idpInFlight = (idpData?.queue.runningRuns ?? 0) + (idpData?.queue.queuedRuns ?? 0);

  const fraudOnline = snapshot?.fraud?.ok ?? false;
  const fraudData = snapshot?.fraud?.ok ? snapshot.fraud.data : null;
  const fraudTotal = fraudData?.total ?? 0;
  const fraudFourEyes = fraudData?.requires_four_eyes_count ?? 0;
  const fraudHighRisk =
    (fraudData?.counts_by_severity.critical ?? 0) + (fraudData?.counts_by_severity.high ?? 0);

  const coreOnline = snapshot?.core?.ok ?? false;
  const coreData = snapshot?.core?.ok ? snapshot.core.data : null;
  const pendingMaker = coreData?.pending_maker ?? 0;
  const waitingChecker = coreData?.waiting_checker ?? 0;
  const auditEventsTotal = coreData?.audit_events_total ?? 0;

  async function handleVerifyChain() {
    setVerifying(true);
    try {
      const result = await verifyCoreAuditChain();
      setChainResult(result);
      if (result.valid) {
        toast.success(t("hubLive.chainValid", { count: result.checked_count }));
      } else {
        toast.error(t("hubLive.chainBroken", { id: result.first_broken_id ?? "?" }));
      }
    } catch {
      toast.error(t("hubLive.chainVerifyFailed"));
    } finally {
      setVerifying(false);
    }
  }

  const licensePill = (
    <span
      className={cn(
        "inline-flex h-6 shrink-0 items-center gap-1.5 rounded-full px-2.5 text-xs font-medium",
        entitlements.status === "grace"
          ? "bg-warn-wash text-warn-ink"
          : "bg-pass-wash text-pass-ink",
      )}
    >
      <StatusGlyph
        status={entitlements.status === "grace" ? "warning" : "passed"}
        className="size-3"
      />
      <span>{entitlements.status === "grace" ? t("licenseGrace") : t("licenseActive")}</span>
    </span>
  );

  return (
    <Page
      title={t("hubTitle")}
      description={t("hubSubtitle")}
      status={licensePill}
      actions={
        hasCore && canVerifyAudit ? (
          <Button
            variant="secondary"
            size="sm"
            onClick={() => void handleVerifyChain()}
            disabled={verifying}
          >
            <ShieldCheck aria-hidden />
            <span>{verifying ? t("hubLive.verifyingChain") : t("hubLive.verifyChain")}</span>
          </Button>
        ) : undefined
      }
    >
      <div className="flex flex-col gap-6">
        {entitlements.warning ? (
          <output className="block rounded-lg border border-warn/40 bg-warn-wash px-4 py-3 text-[13px] text-ink">
            {entitlements.warning}
          </output>
        ) : null}

        {chainResult ? (
          <output
            className={cn(
              "flex items-center gap-2 rounded-lg border px-4 py-2.5 text-[13px]",
              chainResult.valid
                ? "border-pass/30 bg-pass-wash/60 text-pass-ink"
                : "border-fail/40 bg-fail-wash text-fail-ink",
            )}
          >
            <StatusGlyph status={chainResult.valid ? "passed" : "failed"} />
            <span>
              {chainResult.valid
                ? t("hubLive.chainValid", { count: chainResult.checked_count })
                : t("hubLive.chainBroken", { id: chainResult.first_broken_id ?? "?" })}
            </span>
          </output>
        ) : null}

        {kpiCount > 0 ? (
          <div className={cn(card, "grid", kpiGridClass(kpiCount))}>
            {queryIdp ? (
              <>
                <Figure
                  label={t("hubLive.kpiIdpRuns")}
                  value={idpOnline ? <AnimatedNumber value={idpRuns7d} format={integer} /> : "—"}
                  foot={
                    idpOnline ? (
                      <Link href="/dashboard" className="text-xs text-ink-3 hover:text-ink">
                        {t("hubLive.kpiInFlight", { count: idpInFlight })}
                      </Link>
                    ) : (
                      <span className="text-xs text-ink-3">{t("hubLive.serviceOffline")}</span>
                    )
                  }
                />
                <Figure
                  label={t("hubLive.kpiIdpReview")}
                  value={idpOnline ? <AnimatedNumber value={idpToReview} format={integer} /> : "—"}
                  tone={idpOnline && idpToReview > 0 ? "text-fail-ink" : undefined}
                  foot={
                    idpOnline ? (
                      <Link
                        href="/audits?outcome=review"
                        className="text-xs text-ink-3 hover:text-ink"
                      >
                        {t("hubLive.openQueue")}
                      </Link>
                    ) : (
                      <span className="text-xs text-ink-3">{t("hubLive.serviceOffline")}</span>
                    )
                  }
                />
              </>
            ) : null}

            {hasFraud ? (
              <>
                <Figure
                  label={t("hubLive.kpiFraudScans")}
                  value={fraudOnline ? <AnimatedNumber value={fraudTotal} format={integer} /> : "—"}
                  foot={
                    fraudOnline ? (
                      <Link href="/fraud" className="text-xs text-ink-3 hover:text-ink">
                        {t("hubLive.kpiHighRisk", { count: fraudHighRisk })}
                      </Link>
                    ) : (
                      <span className="text-xs text-ink-3">{t("hubLive.serviceOffline")}</span>
                    )
                  }
                />
                <Figure
                  label={t("hubLive.kpiFraudFlagged")}
                  value={
                    fraudOnline ? <AnimatedNumber value={fraudFourEyes} format={integer} /> : "—"
                  }
                  tone={fraudOnline && fraudFourEyes > 0 ? "text-fail-ink" : undefined}
                  foot={
                    fraudOnline ? (
                      <Link href="/fraud" className="text-xs text-ink-3 hover:text-ink">
                        {t("hubLive.reviewScans")}
                      </Link>
                    ) : (
                      <span className="text-xs text-ink-3">{t("hubLive.serviceOffline")}</span>
                    )
                  }
                />
              </>
            ) : null}

            {hasCore ? (
              <>
                <Figure
                  label={t("hubLive.kpiApprovalsPending")}
                  value={
                    coreOnline ? (
                      <AnimatedNumber value={pendingMaker + waitingChecker} format={integer} />
                    ) : (
                      "—"
                    )
                  }
                  tone={coreOnline && waitingChecker > 0 ? "text-fail-ink" : undefined}
                  foot={
                    coreOnline ? (
                      <Link href="/cases" className="text-xs text-ink-3 hover:text-ink">
                        {t("hubLive.kpiMakerCheckerSplit", {
                          maker: pendingMaker,
                          checker: waitingChecker,
                        })}
                      </Link>
                    ) : (
                      <span className="text-xs text-ink-3">{t("hubLive.serviceOffline")}</span>
                    )
                  }
                />
                <Figure
                  label={t("hubLive.kpiAuditEvents")}
                  value={
                    coreOnline ? <AnimatedNumber value={auditEventsTotal} format={integer} /> : "—"
                  }
                  foot={
                    coreOnline ? (
                      <span className="text-xs text-ink-3">{t("hubLive.sha256Ledger")}</span>
                    ) : (
                      <span className="text-xs text-ink-3">{t("hubLive.serviceOffline")}</span>
                    )
                  }
                />
              </>
            ) : null}
          </div>
        ) : null}

        <Section title={t("hubLive.modulesSection")} hint={t("hubLive.modulesHint")}>
          <div className={cn(card, "divide-y divide-line")}>
            {hasIdp ? (
              <div className="flex flex-col gap-3 px-4 py-4 md:flex-row md:items-center md:justify-between">
                <div className="min-w-0 flex-1 space-y-1.5">
                  <div className="flex flex-wrap items-center gap-2">
                    {legacyIdp ? (
                      <StatusGlyph
                        status={
                          snapshot?.idp === undefined ? "waiting" : idpOnline ? "live" : "failed"
                        }
                      />
                    ) : null}
                    <h3 className="text-[14px] font-semibold text-ink">{t("idp")}</h3>
                    {snapshot?.idp && !idpOnline ? (
                      <span className="text-xs text-fail-ink">{t("hubLive.serviceOffline")}</span>
                    ) : null}
                  </div>
                  <p className="max-w-2xl text-[13px] text-ink-3">{t("idpDesc")}</p>
                  {queryIdp && idpOnline && idpData ? (
                    <div className="flex flex-wrap items-center gap-x-5 gap-y-1 pt-0.5">
                      <MetricPill
                        label={t("hubLive.kpiIdpRuns")}
                        value={format.number(idpRuns7d)}
                      />
                      <MetricPill
                        label={t("hubLive.kpiIdpReview")}
                        value={format.number(idpToReview)}
                        tone={idpToReview > 0 ? "fail" : "pass"}
                      />
                      <MetricPill
                        label={t("hubLive.activeQueue")}
                        value={format.number(idpInFlight)}
                        tone={idpInFlight > 0 ? "warn" : "neutral"}
                      />
                    </div>
                  ) : null}
                </div>
                <div className="flex shrink-0 flex-wrap items-center gap-2">
                  {canWriteWorkflow ? (
                    <Button variant="ghost" size="sm" render={<Link href="/workflows/new" />}>
                      <Plus aria-hidden />
                      <span>{t("hubLive.newWorkflow")}</span>
                    </Button>
                  ) : null}
                  <Button
                    variant="secondary"
                    size="sm"
                    render={<Link href={idpWorkspacePath(entitlements)} />}
                  >
                    <span>{t("openWorkspace")}</span>
                    <ArrowRight aria-hidden />
                  </Button>
                </div>
              </div>
            ) : null}

            {hasFraud ? (
              <div className="flex flex-col gap-3 px-4 py-4 md:flex-row md:items-center md:justify-between">
                <div className="min-w-0 flex-1 space-y-1.5">
                  <div className="flex flex-wrap items-center gap-2">
                    <StatusGlyph
                      status={
                        snapshot?.fraud === undefined ? "waiting" : fraudOnline ? "live" : "failed"
                      }
                    />
                    <h3 className="text-[14px] font-semibold text-ink">{t("fraud")}</h3>
                    {snapshot?.fraud && !fraudOnline ? (
                      <span className="text-xs text-fail-ink">{t("hubLive.serviceOffline")}</span>
                    ) : null}
                  </div>
                  <p className="max-w-2xl text-[13px] text-ink-3">{t("fraudDesc")}</p>
                  {fraudOnline ? (
                    <div className="flex flex-wrap items-center gap-x-5 gap-y-1 pt-0.5">
                      <MetricPill
                        label={t("hubLive.kpiFraudScans")}
                        value={format.number(fraudTotal)}
                      />
                      <MetricPill
                        label={t("hubLive.kpiFraudFlagged")}
                        value={format.number(fraudFourEyes)}
                        tone={fraudFourEyes > 0 ? "fail" : "pass"}
                      />
                      <MetricPill
                        label={t("hubLive.highRiskLabel")}
                        value={format.number(fraudHighRisk)}
                        tone={fraudHighRisk > 0 ? "warn" : "neutral"}
                      />
                    </div>
                  ) : null}
                </div>
                <div className="flex shrink-0 flex-wrap items-center gap-2">
                  <Button variant="ghost" size="sm" render={<Link href="/fraud?new=1" />}>
                    <Plus aria-hidden />
                    <span>{t("hubLive.newScan")}</span>
                  </Button>
                  <Button variant="secondary" size="sm" render={<Link href="/fraud" />}>
                    <span>{t("openWorkspace")}</span>
                    <ArrowRight aria-hidden />
                  </Button>
                </div>
              </div>
            ) : null}
          </div>
        </Section>

        {hasCore ? (
          <section className={card}>
            <CardHeader
              title={t("pipelinesTitle")}
              hint={t("pipelinesDesc")}
              action={
                <span className="inline-flex shrink-0 items-center gap-1.5 text-xs text-ink-3">
                  <StatusGlyph
                    status={
                      snapshot?.core === undefined ? "waiting" : coreOnline ? "live" : "failed"
                    }
                  />
                  <span>
                    {coreOnline ? t("hubLive.serviceOnline") : t("hubLive.serviceOffline")}
                  </span>
                </span>
              }
            />
            <div className="flex flex-col gap-4 px-4 py-4 md:flex-row md:items-center md:justify-between">
              {coreOnline && coreData ? (
                <div className="flex flex-wrap items-center gap-x-6 gap-y-2">
                  <MetricPill
                    label={t("hubLive.pendingMaker")}
                    value={format.number(coreData.pending_maker)}
                    tone={coreData.pending_maker > 0 ? "warn" : "neutral"}
                  />
                  <MetricPill
                    label={t("hubLive.waitingChecker")}
                    value={format.number(coreData.waiting_checker)}
                    tone={coreData.waiting_checker > 0 ? "fail" : "pass"}
                  />
                  <MetricPill
                    label={t("hubLive.approved")}
                    value={format.number(coreData.approved)}
                    tone="pass"
                  />
                  <MetricPill
                    label={t("hubLive.kpiAuditEvents")}
                    value={format.number(coreData.audit_events_total)}
                  />
                </div>
              ) : (
                <p className="text-[13px] text-ink-3">{t("hubLive.coreOfflineHint")}</p>
              )}
              <div className="flex shrink-0 flex-wrap items-center gap-2">
                <Button variant="secondary" size="sm" render={<Link href="/cases?new=1" />}>
                  <Plus aria-hidden />
                  <span>{t("hubLive.newPipeline")}</span>
                </Button>
                <Button variant="primary" size="sm" render={<Link href="/cases" />}>
                  <span>{t("openWorkspace")}</span>
                  <ArrowRight aria-hidden />
                </Button>
              </div>
            </div>
          </section>
        ) : null}
      </div>
    </Page>
  );
}
