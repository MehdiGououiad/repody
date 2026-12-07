"use client";

import { useQuery } from "@tanstack/react-query";
import { useShortcut, useShortcutHint } from "@ui-sdk/react/shortcuts";
import { PanelLeft, Plus, Search } from "lucide-react";
import { AnimatePresence, motion } from "motion/react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { useTranslations } from "next-intl";
import { useState } from "react";
import { useCan, useNavItems } from "@/components/auth/access-context";
import { UserMenu } from "@/components/auth/user-menu";
import { Button } from "@/components/ui/button";
import { Kbd } from "@/components/ui/kbd";
import { StatusGlyph } from "@/components/ui/status-glyph";
import { Tooltip } from "@/components/ui/tooltip";
import { listWorkflows, WORKFLOWS_QUERY_KEY } from "@/lib/api/core-workflows";
import {
  CASES_NAV_ITEMS,
  FRAUD_NAV_ITEMS,
  HUB_NAV_ITEMS,
  isNavActive,
  type MainNavItem,
} from "@/lib/navigation";
import { useBrand } from "@/lib/theme/brand-context";
import { cn } from "@/lib/utils";
import { useEntitlements, useHasCore, useHasModule } from "@/modules/core/entitlement-context";
import { resolveActiveWorkspace } from "@/modules/core/manifests";
import { useFraudSummary, usePlatformSummary } from "@/modules/core/platform-queries";
import { WorkspaceSwitcher } from "@/modules/core/workspace-switcher";
import { BackendStatus } from "./backend-status";
import { openCommandPalette } from "./command-palette";

const LIVE_MS = 30_000;

/** The brand: the client's logo when set, else a simple mark and the product name. */
export function BrandMark() {
  const brand = useBrand();
  if (brand.logoUrl) {
    // oxlint-disable-next-line nextjs/no-img-element -- a client's logo comes from any URL.
    return <img src={brand.logoUrl} alt={brand.name} className="h-5 w-auto max-w-[140px]" />;
  }
  return (
    <span className="flex min-w-0 items-center gap-2">
      <span
        aria-hidden
        className="flex size-5 shrink-0 items-center justify-center rounded-[5px] bg-accent text-2xs font-semibold text-on-accent shadow-[inset_0_1px_0_oklch(1_0_0/0.2)]"
      >
        {brand.name.slice(0, 1).toUpperCase()}
      </span>
      <span className="truncate text-[13px] font-semibold text-ink">{brand.name}</span>
    </span>
  );
}

/** A live count beside a nav item; ticks when it changes. */
function Count({ value, tone = "neutral" }: { value: number; tone?: "neutral" | "fail" }) {
  if (!value) return null;
  return (
    <AnimatePresence mode="popLayout" initial={false}>
      <motion.span
        key={value}
        initial={{ y: -6, opacity: 0 }}
        animate={{ y: 0, opacity: 1 }}
        exit={{ y: 6, opacity: 0 }}
        transition={{ duration: 0.2, ease: [0.23, 1, 0.32, 1] }}
        className={cn(
          "ms-auto inline-flex h-4 min-w-4 items-center justify-center rounded-full px-1 text-2xs font-semibold tabular-nums",
          tone === "fail" ? "bg-fail-wash text-fail-ink" : "bg-selected text-ink-2",
        )}
      >
        {value}
      </motion.span>
    </AnimatePresence>
  );
}

const navRow =
  "group flex h-7 items-center gap-2 rounded-md px-2 text-[13px] font-medium transition-colors duration-100";

export function SidebarContent({ onNavigate }: { onNavigate?: () => void }) {
  const pathname = usePathname();
  const t = useTranslations("nav");
  const tShell = useTranslations("shell");
  const searchHint = useShortcutHint("mod+k");
  const entitlements = useEntitlements();
  const hasIdp = useHasModule("idp");
  const hasFraud = useHasModule("fraud");
  const hasCore = useHasCore();
  const activeWorkspace = resolveActiveWorkspace(pathname, entitlements);

  const canReadWorkflows = useCan("workflow:read");
  const canWriteWorkflow = useCan("workflow:write");
  const canManageClients = useCan("clients:manage");
  const idpNavItems = useNavItems();

  const rawNavItems: MainNavItem[] =
    activeWorkspace === "fraud"
      ? FRAUD_NAV_ITEMS
      : activeWorkspace === "cases"
        ? CASES_NAV_ITEMS
        : activeWorkspace === "hub"
          ? HUB_NAV_ITEMS
          : idpNavItems;

  const navItems = rawNavItems.filter((item) => {
    if (item.href === "/workflows" && (!hasIdp || !canReadWorkflows)) return false;
    if (item.href === "/fraud" && !hasFraud) return false;
    if (item.href === "/admin" && !canManageClients) return false;
    return true;
  });

  const quickCreate =
    activeWorkspace === "idp" && hasIdp && canWriteWorkflow
      ? { href: "/workflows/new", label: t("newWorkflow") }
      : activeWorkspace === "fraud" && hasFraud
        ? { href: "/fraud?new=1", label: t("newScan") }
        : hasCore
          ? { href: "/cases?new=1", label: t("newPipeline") }
          : null;

  const workflowsQuery = useQuery({
    queryKey: WORKFLOWS_QUERY_KEY,
    queryFn: ({ signal }) => listWorkflows(signal),
    refetchInterval: LIVE_MS,
    retry: false,
    enabled: hasIdp && activeWorkspace === "idp" && canReadWorkflows,
  });
  const fraudSummary = useFraudSummary(hasFraud).data;
  const coreSummary = usePlatformSummary(hasCore).data;

  const fraudFlagged = fraudSummary?.requires_four_eyes_count ?? 0;
  const waitingChecker = coreSummary?.waiting_checker ?? 0;
  const pendingMaker = coreSummary?.pending_maker ?? 0;
  const recent = activeWorkspace === "idp" ? (workflowsQuery.data ?? []).slice(0, 5) : [];

  return (
    <div className="flex h-full flex-col gap-3 px-2 py-2.5">
      <div className="flex h-7 items-center justify-between gap-2 ps-1.5">
        <BrandMark />
        {quickCreate ? (
          <Tooltip label={quickCreate.label} shortcut="C">
            <Link
              href={quickCreate.href}
              onClick={onNavigate}
              aria-label={quickCreate.label}
              className="flex size-7 shrink-0 items-center justify-center rounded-md bg-raised text-ink-2 shadow-panel transition-colors duration-100 hover:bg-hover hover:text-ink"
            >
              <Plus className="size-3.5" aria-hidden />
            </Link>
          </Tooltip>
        ) : null}
      </div>

      <WorkspaceSwitcher onNavigate={onNavigate} />

      <Button
        variant="ghost"
        onClick={openCommandPalette}
        className="w-full justify-start gap-2 px-2 font-normal text-ink-3"
      >
        <Search className="size-3.5 shrink-0" aria-hidden />
        <span className="flex-1 text-start">{tShell("search")}</span>
        <Kbd>{searchHint.text}</Kbd>
      </Button>

      <nav className="flex flex-col gap-px" aria-label={t("main")}>
        {navItems.map(({ href, labelKey, icon: Icon }) => {
          const active = isNavActive(pathname, href);
          return (
            <Link
              key={href}
              href={href}
              onClick={onNavigate}
              aria-current={active ? "page" : undefined}
              className={cn(
                navRow,
                active ? "bg-selected text-ink" : "text-ink-2 hover:bg-hover hover:text-ink",
              )}
            >
              <Icon
                className={cn("size-3.5 shrink-0", active ? "text-ink" : "text-ink-3")}
                strokeWidth={2}
                aria-hidden
              />
              <span className="truncate">{t(labelKey)}</span>
              {labelKey === "fraud" ? <Count value={fraudFlagged} tone="fail" /> : null}
              {labelKey === "cases" ? (
                waitingChecker > 0 ? (
                  <Count value={waitingChecker} tone="fail" />
                ) : (
                  <Count value={pendingMaker} tone="neutral" />
                )
              ) : null}
            </Link>
          );
        })}
      </nav>

      {recent.length ? (
        <div className="flex min-h-0 flex-col gap-px">
          <p className="px-2 pb-1 text-xs font-medium text-ink-3">{tShell("recentWorkflows")}</p>
          {recent.map((workflow) => {
            const href = `/workflows/${encodeURIComponent(workflow.id)}/edit`;
            const active = pathname.startsWith(`/workflows/${workflow.id}`);
            return (
              <Link
                key={workflow.id}
                href={href}
                onClick={onNavigate}
                className={cn(
                  navRow,
                  "font-normal",
                  active ? "bg-selected text-ink" : "text-ink-2 hover:bg-hover hover:text-ink",
                )}
              >
                <StatusGlyph status={workflow.published_version != null ? "live" : "draft"} />
                <span className="truncate">{workflow.name}</span>
                {workflow.published_version != null ? (
                  <span className="ms-auto font-mono text-2xs tabular-nums text-ink-3">
                    v{workflow.published_version}
                  </span>
                ) : null}
              </Link>
            );
          })}
        </div>
      ) : null}

      <div className="mt-auto flex flex-col gap-1">
        <BackendStatus />
        <UserMenu />
      </div>
    </div>
  );
}

export function AppSidebar() {
  const tShell = useTranslations("shell");
  const [collapsed, setCollapsed] = useState(false);
  useShortcut("[", () => setCollapsed((value) => !value), { description: tShell("collapse") });
  return (
    <>
      <motion.aside
        initial={false}
        animate={{ width: collapsed ? 0 : 224, opacity: collapsed ? 0 : 1 }}
        transition={{ duration: 0.2, ease: [0.23, 1, 0.32, 1] }}
        className="hidden shrink-0 overflow-hidden md:block"
        aria-hidden={collapsed || undefined}
        inert={collapsed || undefined}
      >
        <div className="h-full w-[224px]">
          <SidebarContent />
        </div>
      </motion.aside>
      {collapsed ? (
        <Tooltip label={tShell("expand")} shortcut="[" side="right">
          <Button
            variant="ghost"
            size="icon-sm"
            onClick={() => setCollapsed(false)}
            aria-label={tShell("expand")}
            className="fixed start-2.5 top-2.5 z-30 hidden size-7 cursor-pointer items-center justify-center rounded-md text-ink-3 hover:bg-hover hover:text-ink md:flex"
          >
            <PanelLeft className="size-3.5" aria-hidden />
          </Button>
        </Tooltip>
      ) : null}
    </>
  );
}
