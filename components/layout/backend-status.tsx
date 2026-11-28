"use client";

import { useQuery } from "@tanstack/react-query";
import { RefreshCw, X } from "lucide-react";
import { useTranslations } from "next-intl";
import { Button } from "@/components/ui/button";
import {
  Popover,
  PopoverClose,
  PopoverContent,
  PopoverDescription,
  PopoverTitle,
  PopoverTrigger,
} from "@/components/ui/popover";
import { StatusGlyph } from "@/components/ui/status-glyph";
import { cn } from "@/lib/utils";
import { useHasCore, useHasModule, useOidcEnabled } from "@/modules/core/entitlement-context";

const REFRESH_MS = 30_000;

type ServiceId = "idp" | "fraud" | "core";

type ServiceProbe = {
  id: ServiceId;
  serviceName: string;
  ok: boolean;
  latencyMs: number | null;
};

type ServiceSpec = {
  id: ServiceId;
  serviceName: string;
  url: string;
};

async function probeService(spec: ServiceSpec): Promise<ServiceProbe> {
  const started = performance.now();
  try {
    const response = await fetch(spec.url, { cache: "no-store" });
    const latencyMs = Math.max(1, Math.round(performance.now() - started));
    return {
      id: spec.id,
      serviceName: spec.serviceName,
      ok: response.ok,
      latencyMs,
    };
  } catch {
    return {
      id: spec.id,
      serviceName: spec.serviceName,
      ok: false,
      latencyMs: null,
    };
  }
}

async function probeAll(specs: ServiceSpec[]): Promise<ServiceProbe[]> {
  const settled = await Promise.allSettled(specs.map((spec) => probeService(spec)));
  return specs.map((spec, index) => {
    const entry = settled[index];
    if (entry?.status === "fulfilled") return entry.value;
    return { id: spec.id, serviceName: spec.serviceName, ok: false, latencyMs: null };
  });
}

/** Quiet sidebar footer health indicator that opens a live per-service liveness popover. */
export function BackendStatus() {
  const t = useTranslations("shell.health");
  const hasIdp = useHasModule("idp");
  const hasFraud = useHasModule("fraud");
  const hasCore = useHasCore();
  const oidcEnabled = useOidcEnabled();

  const specs: ServiceSpec[] = [
    ...(hasIdp
      ? [{ id: "idp" as const, serviceName: "repody-idp", url: "/api/v1/healthz/live" }]
      : []),
    ...(hasFraud
      ? [{ id: "fraud" as const, serviceName: "repody-fraud", url: "/api/fraud/v1/healthz/live" }]
      : []),
    ...(hasCore
      ? [{ id: "core" as const, serviceName: "repody-core", url: "/api/core/v1/healthz/live" }]
      : []),
  ];

  const {
    data: probes,
    isFetching,
    refetch,
  } = useQuery({
    queryKey: ["service-health", hasIdp, hasFraud, hasCore],
    queryFn: () => probeAll(specs),
    refetchInterval: REFRESH_MS,
    retry: false,
    enabled: specs.length > 0,
  });

  if (specs.length === 0) return null;

  const list: ServiceProbe[] =
    probes ??
    specs.map((spec) => ({
      id: spec.id,
      serviceName: spec.serviceName,
      ok: true,
      latencyMs: null,
    }));

  const healthyCount = list.filter((item) => item.ok).length;
  const state: "operational" | "degraded" | "offline" =
    healthyCount === list.length ? "operational" : healthyCount > 0 ? "degraded" : "offline";

  const dotClass =
    state === "operational" ? "bg-pass" : state === "degraded" ? "bg-warn" : "bg-fail";
  const labelClass =
    state === "operational"
      ? "text-ink-3 group-hover:text-ink-2"
      : state === "degraded"
        ? "text-warn-ink"
        : "text-fail-ink";

  return (
    <Popover>
      <PopoverTrigger
        aria-label={t("triggerAria", { state: t(state) })}
        className="group flex h-7 w-full cursor-pointer items-center gap-2 rounded-md px-2 text-xs font-medium outline-none transition-colors duration-100 hover:bg-hover focus-visible:shadow-[0_0_0_2px_var(--focus)]"
      >
        <span className={cn("size-1.5 shrink-0 rounded-full", dotClass)} aria-hidden />
        <span className={cn("truncate transition-colors", labelClass)}>{t(state)}</span>
        {specs.length > 1 ? (
          <span className="ms-auto font-mono text-2xs tabular-nums text-ink-3">
            {healthyCount}/{list.length}
          </span>
        ) : null}
      </PopoverTrigger>
      <PopoverContent side="top" align="start" sideOffset={8} className="w-68">
        <div className="flex items-start justify-between gap-2">
          <div>
            <PopoverTitle>{t("title")}</PopoverTitle>
            <PopoverDescription>{t("description")}</PopoverDescription>
          </div>
          <div className="flex shrink-0 items-center gap-1">
            <span
              className={cn(
                "inline-flex h-5 items-center rounded-full px-2 text-2xs font-medium",
                oidcEnabled ? "bg-pass-wash text-pass-ink" : "bg-selected text-ink-2",
              )}
            >
              {oidcEnabled ? t("oidcActive") : t("devMode")}
            </span>
            <PopoverClose
              render={<Button variant="ghost" size="icon-xs" aria-label={t("close")} />}
            >
              <X aria-hidden />
            </PopoverClose>
          </div>
        </div>

        <ul className="mt-3 divide-y divide-line rounded-md border border-line bg-panel">
          {list.map((service) => (
            <li
              key={service.id}
              className="flex h-8 items-center justify-between gap-2 px-2.5 text-xs"
            >
              <span className="flex min-w-0 items-center gap-2">
                <StatusGlyph
                  status={service.ok ? "passed" : "failed"}
                  label={service.ok ? t("online") : t("serviceOffline")}
                />
                <span className="truncate font-mono text-ink">{service.serviceName}</span>
              </span>
              <span className="shrink-0 font-mono text-2xs tabular-nums text-ink-3">
                {service.ok
                  ? service.latencyMs != null
                    ? t("latency", { ms: service.latencyMs })
                    : t("online")
                  : t("serviceOffline")}
              </span>
            </li>
          ))}
        </ul>

        <div className="mt-2.5 flex items-center justify-between">
          <span className="text-2xs text-ink-3">{t("pollInterval")}</span>
          <Button
            variant="ghost"
            size="xs"
            onClick={() => void refetch()}
            disabled={isFetching}
            aria-label={t("refresh")}
          >
            <RefreshCw
              className={cn("size-3", isFetching && "animate-spin motion-reduce:animate-none")}
              aria-hidden
            />
            <span>{t("refresh")}</span>
          </Button>
        </div>
      </PopoverContent>
    </Popover>
  );
}
