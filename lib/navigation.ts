import {
  GitBranch,
  GitCompareArrows,
  Layers,
  type LucideIcon,
  Settings,
  ShieldAlert,
  ShieldCheck,
} from "lucide-react";
import type { Permission } from "@/lib/types";
import type { WorkspaceId } from "@/modules/core/manifests";

export function isNavActive(pathname: string, href: string): boolean {
  return pathname === href || pathname.startsWith(`${href}/`);
}

export type MainNavLabelKey = "hub" | "workflows" | "fraud" | "cases" | "admin" | "settings";

export type MainNavItem = {
  href: string;
  labelKey: MainNavLabelKey;
  icon: LucideIcon;
  /** Shown only to callers with it; Settings is for everyone. */
  permission?: Permission;
};

const NAV_BY_KEY: Record<MainNavLabelKey, MainNavItem> = {
  hub: { href: "/hub", labelKey: "hub", icon: Layers },
  workflows: {
    href: "/workflows",
    labelKey: "workflows",
    icon: GitBranch,
    permission: "workflow:read",
  },
  fraud: { href: "/fraud", labelKey: "fraud", icon: ShieldAlert },
  cases: { href: "/cases", labelKey: "cases", icon: GitCompareArrows },
  admin: { href: "/admin", labelKey: "admin", icon: ShieldCheck, permission: "clients:manage" },
  settings: { href: "/settings", labelKey: "settings", icon: Settings },
};

const WORKSPACE_NAV_ORDER: Record<WorkspaceId, readonly MainNavLabelKey[]> = {
  idp: ["workflows", "cases", "admin", "settings"],
  fraud: ["fraud", "cases", "admin", "settings"],
  cases: ["cases", "workflows", "fraud", "admin", "settings"],
  hub: ["hub", "cases", "workflows", "fraud", "admin", "settings"],
};

export const ALL_NAV_ITEMS: readonly MainNavItem[] = WORKSPACE_NAV_ORDER.hub.map(
  (key) => NAV_BY_KEY[key],
);

export function navItemsForWorkspace(workspace: WorkspaceId): MainNavItem[] {
  return WORKSPACE_NAV_ORDER[workspace].map((key) => NAV_BY_KEY[key]);
}
