"use client";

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
import { useCanCreateWorkflow, useCan, useNavItems } from "@/components/auth/access-context";
import { Dialog, DialogBackdrop, DialogContent, DialogTitle } from "@/components/ui/dialog";
import { popupItem, popupLabel } from "@/components/ui/popup";
import { StatusGlyph } from "@/components/ui/status-glyph";
import { $api } from "@/lib/api/browser";
import {
  CASES_NAV_ITEMS,
  FRAUD_NAV_ITEMS,
  HUB_NAV_ITEMS,
  type MainNavItem,
} from "@/lib/navigation";
import { cn } from "@/lib/utils";
import {
  useHasCore,
  useHasModule,
  useShowModuleSwitcher,
} from "@/modules/core/entitlement-context";
import {
  type CoreCaseListItem,
  type FraudSeverity,
  useRecentCases,
  useRecentFraudAnalyses,
  verifyCoreAuditChain,
} from "@/modules/core/platform-queries";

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
  if (status === "approved") return "passed" as const;
  if (status === "rejected" || status === "failed") return "failed" as const;
  if (status === "waiting_maker" || status === "waiting_checker") return "warning" as const;
  if (status === "in_progress") return "running" as const;
  return "waiting" as const;
}

/** ⌘K: go to any page, workflow, run, fraud scan or pipeline; launch quick actions; switch theme. */
export function CommandPalette() {
  const router = useRouter();
  const tNav = useTranslations("nav");
  const tBar = useTranslations("topbar");
  const tAudits = useTranslations("audits");
  const tFraud = useTranslations("fraud");
  const tWorkspaces = useTranslations("workspaces");
  const { setTheme } = useTheme();
  const idpNavItems = useNavItems();
  const hasIdp = useHasModule("idp");
  const hasFraud = useHasModule("fraud");
  const hasCore = useHasCore();
  const showSwitcher = useShowModuleSwitcher();
  const [open, setOpen] = useState(false);
  const canWriteWorkflow = useCanCreateWorkflow();
  const canReadWorkflows = useCan("workflow:read");
  const canReadRuns = useCan("run:read");
  const canAdminister = useCan("clients:manage");
  const canCreateWorkflow = hasIdp && canWriteWorkflow;

  const extraItems: MainNavItem[] = [
    ...(showSwitcher ? HUB_NAV_ITEMS.filter((x) => x.href !== "/settings") : []),
    ...(hasFraud ? FRAUD_NAV_ITEMS.filter((x) => x.href !== "/settings") : []),
    ...(hasCore ? CASES_NAV_ITEMS.filter((x) => x.href === "/cases") : []),
    ...(canAdminister ? idpNavItems.filter((x) => x.href === "/admin") : []),
  ];
  const seenHrefs = new Set<string>();
  const navItems: MainNavItem[] = [...(hasIdp ? idpNavItems : []), ...extraItems].filter(
    (entry) => {
      if (seenHrefs.has(entry.href)) return false;
      seenHrefs.add(entry.href);
      return true;
    },
  );
  if (!seenHrefs.has("/settings")) {
    const settingsItem = FRAUD_NAV_ITEMS.find((x) => x.href === "/settings");
    if (settingsItem) navItems.push(settingsItem);
  }

  const workflows =
    $api.useQuery("get", "/v1/workflows", {}, { enabled: open && hasIdp && canReadWorkflows }).data
      ?.workflows ?? [];
  const runs =
    $api.useQuery(
      "get",
      "/v1/audits",
      { params: { query: { limit: 8, offset: 0 } } },
      { enabled: open && hasIdp && canReadRuns },
    ).data?.audits ?? [];
  const fraudAnalyses = useRecentFraudAnalyses(open && hasFraud, 6).data?.items ?? [];
  const recentCases = useRecentCases(open && hasCore, 6).data?.items ?? [];

  const hasActions = canCreateWorkflow || hasFraud || hasCore;

  async function runVerifyAuditChain() {
    try {
      const result = await verifyCoreAuditChain();
      if (result.valid) {
        toast.success(tWorkspaces("hubLive.chainValid", { count: result.checked_count }));
      } else {
        toast.error(tWorkspaces("hubLive.chainBroken", { id: result.first_broken_id ?? "?" }));
      }
    } catch {
      toast.error(tWorkspaces("hubLive.chainVerifyFailed"));
    }
  }

  const actions: Record<string, () => void> = {
    "new-workflow": () => router.push("/workflows/new"),
    "new-scan": () => router.push("/fraud?new=1"),
    "new-pipeline": () => router.push("/cases?new=1"),
    "verify-audit-chain": () => {
      void runVerifyAuditChain();
    },
    "theme-light": () => setTheme("light"),
    "theme-dark": () => setTheme("dark"),
    "theme-system": () => setTheme("system"),
  };

  return (
    <Dialog controller={palette} onOpenChange={setOpen}>
      <DialogBackdrop />
      <DialogContent className="top-[12vh] w-[min(620px,calc(100vw-2rem))]">
        <DialogTitle className="sr-only">{tBar("searchPlaceholder")}</DialogTitle>
        <Command
          onAction={(value) => {
            if (actions[value]) actions[value]();
            else router.push(value);
            palette.close();
          }}
        >
          <div className="flex items-center gap-2.5 border-b border-line px-4">
            <Search className="size-4 shrink-0 text-ink-3" aria-hidden />
            <CommandInput
              aria-label={tBar("searchPlaceholder")}
              placeholder={tBar("searchPlaceholder")}
              className="h-12 flex-1 bg-transparent text-[15px] text-ink outline-none placeholder:text-ink-4"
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
                {hasFraud ? (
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
                {hasCore ? (
                  <>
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
                  </>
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
                    value={`/workflows/${workflow.id}/edit`}
                    keywords={[workflow.name, workflow.id]}
                    className={item}
                  >
                    <StatusGlyph status={workflow.status === "active" ? "live" : "draft"} />
                    <span className="truncate">{workflow.name}</span>
                  </CommandItem>
                ))}
              </CommandGroup>
            ) : null}
            {runs.length ? (
              <CommandGroup>
                <CommandGroupLabel className={popupLabel}>
                  {tBar("commandGroups.runs")}
                </CommandGroupLabel>
                {runs.map((audit) => (
                  <CommandItem
                    key={audit.id}
                    value={`/audits/${audit.id}`}
                    keywords={[audit.workflowName, audit.id]}
                    className={item}
                  >
                    <StatusGlyph status={audit.status} label={tAudits(`status.${audit.status}`)} />
                    <span className="truncate">{audit.workflowName}</span>
                    <span className="ms-auto font-mono text-xs text-ink-3">
                      {audit.id.slice(-6)}
                    </span>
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
                  const title = analysis.source_filenames[0] || analysis.id.slice(-8);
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
            {recentCases.length ? (
              <CommandGroup>
                <CommandGroupLabel className={popupLabel}>
                  {tBar("commandGroups.cases")}
                </CommandGroupLabel>
                {recentCases.map((entry) => {
                  const title = entry.external_ref || entry.id.slice(-8);
                  return (
                    <CommandItem
                      key={entry.id}
                      value={`/cases/${entry.id}`}
                      keywords={[title, entry.id, entry.status]}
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
