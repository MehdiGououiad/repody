"use client";

import { useQuery } from "@tanstack/react-query";
import {
  Command,
  CommandEmpty,
  CommandGroup,
  CommandGroupLabel,
  CommandInput,
  CommandItem,
  CommandItemIcon,
  CommandList,
} from "@ui-sdk/react/command";
import { createDialogController } from "@ui-sdk/react/dialog";
import { toast } from "@ui-sdk/react/toast";
import {
  GitCompareArrows,
  Monitor,
  Moon,
  Plus,
  Search,
  ShieldAlert,
  ShieldCheck,
  Sun,
} from "lucide-react";
import { useRouter } from "next/navigation";
import { useTranslations } from "next-intl";
import { useTheme } from "next-themes";
import { useState } from "react";
import { useDebounce } from "use-debounce";
import { useCan } from "@/components/auth/access-context";
import { Dialog, DialogBackdrop, DialogContent, DialogTitle } from "@/components/ui/dialog";
import { popupItem, popupLabel } from "@/components/ui/popup";
import { StatusGlyph } from "@/components/ui/status-glyph";
import { getListWorkflowsQueryOptions } from "@/lib/api/generated/core/workflows/workflows";
import { ALL_NAV_ITEMS } from "@/lib/navigation";
import { canLeave } from "@/lib/navigation-guard";
import { cn } from "@/lib/utils";
import {
  useHasCore,
  useHasModule,
  useShowModuleSwitcher,
} from "@/modules/core/entitlement-context";
import { verifyAuditChain } from "@/lib/api/generated/core/audit/audit";
import {
  type CoreCaseListItem,
  useRecentCases,
  useRecentFraudAnalyses,
} from "@/modules/core/platform-queries";
import type { FraudSeverity } from "@/modules/fraud/types";

const palette = createDialogController();

/** Opens the palette from anywhere (the sidebar's search, ⌘K, /). */
export function openCommandPalette() {
  void palette.open();
}

const item = cn(popupItem, "h-8 data-highlighted:bg-selected");

function severityGlyph(severity: FraudSeverity) {
  if (severity === "clean") return "passed" as const;
  if (severity === "low" || severity === "medium") return "warning" as const;
  return "failed" as const;
}

function caseGlyph(status: CoreCaseListItem["status"]) {
  if (status === "approved" || status === "completed") return "passed" as const;
  if (status === "rejected" || status === "failed") return "failed" as const;
  if (status === "waiting_maker" || status === "waiting_checker") return "warning" as const;
  if (status === "in_progress") return "running" as const;
  return "waiting" as const;
}

/** ⌘K: go to any page, Core workflow, fraud scan or case; launch quick actions; switch theme. */
export function CommandPalette() {
  const router = useRouter();
  const tNav = useTranslations("nav");
  const tBar = useTranslations("topbar");
  const tFraud = useTranslations("fraud");
  const tWorkspaces = useTranslations("workspaces");
  const { setTheme } = useTheme();
  const hasIdp = useHasModule("idp");
  const hasFraud = useHasModule("fraud");
  const hasCore = useHasCore();
  const showSwitcher = useShowModuleSwitcher();
  const [open, setOpen] = useState(false);
  const canCreate = useCan("case:write");
  const canReadWorkflows = useCan("case:read");
  const canManageClients = useCan("clients:manage");
  const canVerifyChain = useCan("audit:verify");
  const canCreateWorkflow = hasIdp && canCreate;
  const canCreateScan = hasFraud && canCreate;
  const canCreatePipeline = hasCore && canCreate;
  const canVerify = hasCore && canVerifyChain;

  const navItems = ALL_NAV_ITEMS.filter((entry) => {
    if (entry.href === "/hub" && !showSwitcher) return false;
    if (entry.href === "/cases" && !hasCore) return false;
    if (entry.href === "/workflows" && (!hasIdp || !canReadWorkflows)) return false;
    if (entry.href === "/fraud" && !hasFraud) return false;
    if (entry.href === "/admin" && !canManageClients) return false;
    return true;
  });

  const workflows =
    useQuery({
      ...getListWorkflowsQueryOptions(),
      enabled: open && hasIdp && canReadWorkflows,
      retry: false,
    }).data ?? [];
  const fraudAnalyses = useRecentFraudAnalyses(open && hasFraud, 6).data?.items ?? [];
  const [query, setQuery] = useState("");
  const [caseQuery] = useDebounce(query.trim(), 250);
  const foundCases = useRecentCases(open && hasCore, 6, caseQuery).data?.items ?? [];

  const hasActions = canCreateWorkflow || canCreateScan || canCreatePipeline || canVerify;

  async function runVerifyAuditChain() {
    try {
      const result = await verifyAuditChain();
      if (result.valid) {
        toast.success(tWorkspaces("hubLive.chainValid", { count: result.checked_count }));
      } else {
        toast.error(tWorkspaces("hubLive.chainBroken", { id: result.first_broken_id ?? "?" }));
      }
    } catch {
      toast.error(tWorkspaces("hubLive.chainVerifyFailed"));
    }
  }

  const go = (href: string) =>
    void canLeave().then((leave) => {
      if (leave) router.push(href);
    });

  const actions: Record<string, () => void> = {
    "new-workflow": () => go("/workflows/new"),
    "new-scan": () => go("/fraud?new=1"),
    "new-pipeline": () => go("/cases?new=1"),
    "verify-audit-chain": () => {
      void runVerifyAuditChain();
    },
    "theme-light": () => setTheme("light"),
    "theme-dark": () => setTheme("dark"),
    "theme-system": () => setTheme("system"),
  };

  return (
    <Dialog
      controller={palette}
      onOpenChange={(next) => {
        setOpen(next);
        if (next) setQuery("");
      }}
    >
      <DialogBackdrop />
      <DialogContent className="top-[12vh] w-[min(620px,calc(100vw-2rem))]">
        <DialogTitle className="sr-only">{tBar("searchPlaceholder")}</DialogTitle>
        <Command
          filter="contains"
          query={query}
          onQueryChange={setQuery}
          onAction={(value) => {
            if (actions[value]) actions[value]();
            else go(value);
            palette.close();
          }}
        >
          <div className="flex items-center gap-2.5 border-b border-line px-4">
            <Search className="size-4 shrink-0 text-ink-3" aria-hidden />
            <CommandInput
              aria-label={tBar("searchPlaceholder")}
              placeholder={tBar("searchPlaceholder")}
              className="h-12 flex-1 bg-transparent text-[15px] text-ink outline-none placeholder:text-ink-3"
            />
          </div>
          <CommandEmpty className="px-4 py-8 text-center text-[13px] text-ink-3">
            {tBar("noResults")}
          </CommandEmpty>
          <CommandList className="max-h-[52vh] overflow-y-auto overscroll-contain p-1.5">
            {hasActions ? (
              <CommandGroup>
                <CommandGroupLabel className={popupLabel}>
                  {tBar("commandGroups.actions")}
                </CommandGroupLabel>
                {canCreateWorkflow ? (
                  <CommandItem value="new-workflow" className={item}>
                    <CommandItemIcon>
                      <Plus />
                    </CommandItemIcon>
                    {tNav("newWorkflow")}
                    <span className="ms-auto text-xs text-ink-3">C</span>
                  </CommandItem>
                ) : null}
                {canCreateScan ? (
                  <CommandItem
                    value="new-scan"
                    keywords={[tNav("newScan"), tNav("fraud")]}
                    className={item}
                  >
                    <CommandItemIcon>
                      <ShieldAlert />
                    </CommandItemIcon>
                    {tNav("newScan")}
                  </CommandItem>
                ) : null}
                {canCreatePipeline ? (
                  <CommandItem
                    value="new-pipeline"
                    keywords={[tNav("newPipeline"), tNav("cases")]}
                    className={item}
                  >
                    <CommandItemIcon>
                      <GitCompareArrows />
                    </CommandItemIcon>
                    {tNav("newPipeline")}
                  </CommandItem>
                ) : null}
                {canVerify ? (
                  <CommandItem
                    value="verify-audit-chain"
                    keywords={[tWorkspaces("hubLive.verifyChain"), "sha256", "audit"]}
                    className={item}
                  >
                    <CommandItemIcon>
                      <ShieldCheck />
                    </CommandItemIcon>
                    {tWorkspaces("hubLive.verifyChain")}
                  </CommandItem>
                ) : null}
              </CommandGroup>
            ) : null}
            <CommandGroup>
              <CommandGroupLabel className={popupLabel}>
                {tBar("commandGroups.navigate")}
              </CommandGroupLabel>
              {navItems.map(({ href, labelKey, icon: Icon }) => (
                <CommandItem key={href} value={href} keywords={[tNav(labelKey)]} className={item}>
                  <CommandItemIcon>
                    <Icon />
                  </CommandItemIcon>
                  {tNav(labelKey)}
                </CommandItem>
              ))}
            </CommandGroup>
            {workflows.length ? (
              <CommandGroup>
                <CommandGroupLabel className={popupLabel}>
                  {tBar("commandGroups.workflows")}
                </CommandGroupLabel>
                {workflows.map((workflow) => (
                  <CommandItem
                    key={workflow.id}
                    value={`/workflows/${encodeURIComponent(workflow.id)}/edit`}
                    keywords={[workflow.name, workflow.id]}
                    className={item}
                  >
                    <StatusGlyph status={workflow.published_version != null ? "live" : "draft"} />
                    <span className="truncate">{workflow.name}</span>
                    {workflow.published_version != null ? (
                      <span className="ms-auto font-mono text-xs text-ink-3">
                        v{workflow.published_version}
                      </span>
                    ) : null}
                  </CommandItem>
                ))}
              </CommandGroup>
            ) : null}
            {fraudAnalyses.length ? (
              <CommandGroup>
                <CommandGroupLabel className={popupLabel}>
                  {tBar("commandGroups.fraud")}
                </CommandGroupLabel>
                {fraudAnalyses.map((analysis) => {
                  const title = analysis.source_filenames?.[0] || analysis.id.slice(-8);
                  return (
                    <CommandItem
                      key={analysis.id}
                      value={`/fraud/${analysis.id}`}
                      keywords={[title, analysis.id, analysis.severity]}
                      className={item}
                    >
                      <StatusGlyph
                        status={severityGlyph(analysis.severity)}
                        label={tFraud(`severity.${analysis.severity}`)}
                      />
                      <span className="truncate">{title}</span>
                      <span className="ms-auto font-mono text-xs tabular-nums text-ink-3">
                        {analysis.risk_score}/100
                      </span>
                    </CommandItem>
                  );
                })}
              </CommandGroup>
            ) : null}
            {foundCases.length ? (
              <CommandGroup>
                <CommandGroupLabel className={popupLabel}>
                  {tBar("commandGroups.cases")}
                </CommandGroupLabel>
                {foundCases.map((entry) => {
                  const title = entry.external_ref || entry.id.slice(-8);
                  return (
                    <CommandItem
                      key={entry.id}
                      value={`/cases/${entry.id}`}
                      // Core matched it, perhaps by a value of its documents.
                      keywords={[query]}
                      className={item}
                    >
                      <StatusGlyph
                        status={caseGlyph(entry.status)}
                        label={tBar(`caseStatus.${entry.status}`)}
                      />
                      <span className="truncate">{title}</span>
                      <span className="ms-auto text-xs text-ink-3">
                        {tBar(`caseStatus.${entry.status}`)}
                      </span>
                    </CommandItem>
                  );
                })}
              </CommandGroup>
            ) : null}
            <CommandGroup>
              <CommandGroupLabel className={popupLabel}>{tBar("toggleTheme")}</CommandGroupLabel>
              <CommandItem value="theme-light" keywords={[tBar("theme.light")]} className={item}>
                <CommandItemIcon>
                  <Sun />
                </CommandItemIcon>
                {tBar("theme.light")}
              </CommandItem>
              <CommandItem value="theme-dark" keywords={[tBar("theme.dark")]} className={item}>
                <CommandItemIcon>
                  <Moon />
                </CommandItemIcon>
                {tBar("theme.dark")}
              </CommandItem>
              <CommandItem value="theme-system" keywords={[tBar("theme.system")]} className={item}>
                <CommandItemIcon>
                  <Monitor />
                </CommandItemIcon>
                {tBar("theme.system")}
              </CommandItem>
            </CommandGroup>
          </CommandList>
        </Command>
      </DialogContent>
    </Dialog>
  );
}
