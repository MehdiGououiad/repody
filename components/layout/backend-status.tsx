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
import { useOidcEnabled } from "@/modules/core/entitlement-context";

const REFRESH_MS = 30_000;

type ServiceProbe = {
  id: "core";
  serviceName: string;
  ok: boolean;
  latencyMs: number | null;
};

async function probeCore(): Promise<ServiceProbe> {
  const started = performance.now();
  try {
    const response = await fetch("/api/core/v1/healthz/live", { cache: "no-store" });
    const latencyMs = Math.max(1, Math.round(performance.now() - started));
    return { id: "core", serviceName: "repody-core", ok: response.ok, latencyMs };
  } catch {
    return { id: "core", serviceName: "repody-core", ok: false, latencyMs: null };
  }
}

/** Quiet sidebar footer health indicator that opens a live Core liveness popover. */
export function BackendStatus() {
  const t = useTranslations("shell.health");
  const oidcEnabled = useOidcEnabled();

  const {
    data: probe,
    isFetching,
    refetch,
  } = useQuery({
    queryKey: ["service-health", "core"],
    queryFn: probeCore,
    refetchInterval: REFRESH_MS,
    retry: false,
  });

  const service: ServiceProbe = probe ?? {
    id: "core",
    serviceName: "repody-core",
    ok: true,
    latencyMs: null,
  };
  const state: "operational" | "offline" = service.ok ? "operational" : "offline";
  const dotClass = service.ok ? "bg-pass" : "bg-fail";
  const labelClass = service.ok ? "text-ink-3 group-hover:text-ink-2" : "text-fail-ink";

  return (
    <Popover>
      <PopoverTrigger
        aria-label={t("triggerAria", { state: t(state) })}
        className="group flex h-7 w-full cursor-pointer items-center gap-2 rounded-md px-2 text-xs font-medium outline-none transition-colors duration-100 hover:bg-hover focus-visible:shadow-[0_0_0_2px_var(--focus)]"
      >
        <span className={cn("size-1.5 shrink-0 rounded-full", dotClass)} aria-hidden />
        <span className={cn("truncate transition-colors", labelClass)}>{t(state)}</span>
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
          <li className="flex h-8 items-center justify-between gap-2 px-2.5 text-xs">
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
