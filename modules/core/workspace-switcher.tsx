"use client";

import {
  Check,
  ChevronsUpDown,
  FileSearch,
  GitCompareArrows,
  Layers,
  ShieldAlert,
} from "lucide-react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { useTranslations } from "next-intl";
import { useCan } from "@/components/auth/access-context";
import {
  Menu,
  MenuContent,
  MenuGroup,
  MenuGroupLabel,
  MenuItem,
  MenuSeparator,
  MenuTrigger,
} from "@/components/ui/menu";
import { $api } from "@/lib/api/browser";
import { reviewCount } from "@/lib/audits/review";
import { cn } from "@/lib/utils";
import {
  useEntitlements,
  useHasCore,
  useHasModule,
  useShowModuleSwitcher,
} from "./entitlement-context";
import { idpWorkspacePath } from "./entitlements";
import { resolveActiveWorkspace, type WorkspaceId } from "./manifests";
import { useFraudSummary, usePlatformSummary } from "./platform-queries";

const WORKSPACE_META: Record<WorkspaceId, { labelKey: WorkspaceId; icon: typeof Layers }> = {
  hub: { labelKey: "hub", icon: Layers },
  idp: { labelKey: "idp", icon: FileSearch },
  fraud: { labelKey: "fraud", icon: ShieldAlert },
  cases: { labelKey: "cases", icon: GitCompareArrows },
};

function AttentionBadge({ value, tone = "fail" }: { value: number; tone?: "fail" | "neutral" }) {
  if (!value) return null;
  return (
    <span
      className={cn(
        "inline-flex h-4 min-w-4 items-center justify-center rounded-full px-1 text-2xs font-semibold tabular-nums",
        tone === "fail" ? "bg-fail-wash text-fail-ink" : "bg-selected text-ink-2",
      )}
    >
      {value}
    </span>
  );
}

/**
 * Adaptive switcher rendered in the sidebar ONLY when >=2 modules are licensed.
 * Single-module deployments return `null` so users never see unpurchased modules.
 */
export function WorkspaceSwitcher({ onNavigate }: { onNavigate?: () => void }) {
  const pathname = usePathname();
  const entitlements = useEntitlements();
  const showSwitcher = useShowModuleSwitcher();
  const hasIdp = useHasModule("idp");
  const hasFraud = useHasModule("fraud");
  const hasCore = useHasCore();
  const canReadMetrics = useCan("metrics:read");
  const t = useTranslations("workspaces");

  const dashboard = $api.useQuery(
    "get",
    "/v1/dashboard",
    {},
    { refetchInterval: 15_000, enabled: showSwitcher && hasIdp && canReadMetrics },
  ).data;
  const fraudSummary = useFraudSummary(showSwitcher && hasFraud).data;
  const coreSummary = usePlatformSummary(showSwitcher && hasCore).data;

  if (!showSwitcher) return null;

  const idpAttention = dashboard ? reviewCount(dashboard.performanceSeries) : 0;
  const fraudAttention = fraudSummary?.requires_four_eyes_count ?? 0;
  const coreAttention = (coreSummary?.waiting_checker ?? 0) + (coreSummary?.pending_maker ?? 0);
  const coreUrgent = (coreSummary?.waiting_checker ?? 0) > 0;

  const active = resolveActiveWorkspace(pathname, entitlements);
  const current = WORKSPACE_META[active];
  const CurrentIcon = current.icon;

  return (
    <Menu>
      <MenuTrigger
        aria-label={t("switcherLabel")}
        className="flex h-8 w-full cursor-pointer items-center justify-between gap-2 rounded-md border border-line bg-raised px-2.5 text-[13px] font-medium text-ink shadow-[0_1px_2px_var(--shadow-color)] transition-colors hover:bg-hover focus-visible:outline-none focus-visible:shadow-[0_0_0_2px_var(--focus)]"
      >
        <span className="flex min-w-0 items-center gap-2">
          <CurrentIcon className="size-3.5 shrink-0 text-accent-ink" aria-hidden />
          <span className="truncate">{t(current.labelKey)}</span>
        </span>
        <ChevronsUpDown className="size-3.5 shrink-0 text-ink-3" aria-hidden />
      </MenuTrigger>
      <MenuContent align="start" sideOffset={6} className="w-(--anchor-width)">
        <MenuGroup>
          <MenuGroupLabel>{t("switcherLabel")}</MenuGroupLabel>
          <MenuItem
            render={<Link href="/hub" onClick={onNavigate} />}
            className={cn(active === "hub" && "bg-selected")}
          >
            <Layers className="size-3.5 text-ink-3" aria-hidden />
            <span className="flex-1 truncate">{t("hub")}</span>
            {active === "hub" ? <Check className="size-3.5 shrink-0 text-accent-ink" /> : null}
          </MenuItem>
          {hasIdp ? (
            <MenuItem
              render={<Link href={idpWorkspacePath(entitlements)} onClick={onNavigate} />}
              className={cn(active === "idp" && "bg-selected")}
            >
              <FileSearch className="size-3.5 text-ink-3" aria-hidden />
              <span className="flex-1 truncate">{t("idp")}</span>
              <AttentionBadge value={idpAttention} tone="fail" />
              {active === "idp" ? <Check className="size-3.5 shrink-0 text-accent-ink" /> : null}
            </MenuItem>
          ) : null}
          {hasFraud ? (
            <MenuItem
              render={<Link href="/fraud" onClick={onNavigate} />}
              className={cn(active === "fraud" && "bg-selected")}
            >
              <ShieldAlert className="size-3.5 text-ink-3" aria-hidden />
              <span className="flex-1 truncate">{t("fraud")}</span>
              <AttentionBadge value={fraudAttention} tone="fail" />
              {active === "fraud" ? <Check className="size-3.5 shrink-0 text-accent-ink" /> : null}
            </MenuItem>
          ) : null}
        </MenuGroup>
        <MenuSeparator />
        <MenuGroup>
          <MenuItem
            render={<Link href="/cases" onClick={onNavigate} />}
            className={cn(active === "cases" && "bg-selected")}
          >
            <GitCompareArrows className="size-3.5 text-ink-3" aria-hidden />
            <span className="flex-1 truncate">{t("cases")}</span>
            <AttentionBadge value={coreAttention} tone={coreUrgent ? "fail" : "neutral"} />
            {active === "cases" ? <Check className="size-3.5 shrink-0 text-accent-ink" /> : null}
          </MenuItem>
        </MenuGroup>
      </MenuContent>
    </Menu>
  );
}
