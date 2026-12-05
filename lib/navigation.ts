import {
  Activity,
  FileCheck2,
  GitBranch,
  GitCompareArrows,
  Layers,
  LayoutDashboard,
  type LucideIcon,
  Settings,
  ShieldAlert,
  ShieldCheck,
} from "lucide-react";
import type { Permission } from "@/lib/types";

export function isNavActive(pathname: string, href: string): boolean {
  return pathname === href || (href !== "/dashboard" && pathname.startsWith(href));
}

export type MainNavLabelKey =
  | "hub"
  | "dashboard"
  | "operations"
  | "workflows"
  | "audits"
  | "fraud"
  | "cases"
  | "admin"
  | "settings";

export type MainNavItem = {
  href: string;
  labelKey: MainNavLabelKey;
  icon: LucideIcon;
  /** Shown only to callers with it; Settings is for everyone (it shows your access). */
  permission?: Permission;
};

export const ADMIN_NAV_ITEM: MainNavItem = {
  href: "/admin",
  labelKey: "admin",
  icon: ShieldCheck,
  permission: "clients:manage",
};

export const MAIN_NAV_ITEMS: MainNavItem[] = [
  { href: "/dashboard", labelKey: "dashboard", icon: LayoutDashboard, permission: "metrics:read" },
  { href: "/operations", labelKey: "operations", icon: Activity, permission: "run:read" },
  { href: "/workflows", labelKey: "workflows", icon: GitBranch, permission: "workflow:read" },
  { href: "/audits", labelKey: "audits", icon: FileCheck2, permission: "run:read" },
  ADMIN_NAV_ITEM,
  { href: "/settings", labelKey: "settings", icon: Settings },
];

export const FRAUD_NAV_ITEMS: MainNavItem[] = [
  { href: "/fraud", labelKey: "fraud", icon: ShieldAlert },
  { href: "/settings", labelKey: "settings", icon: Settings },
];

export const CASES_NAV_ITEM: MainNavItem = {
  href: "/cases",
  labelKey: "cases",
  icon: GitCompareArrows,
};

export const CASES_NAV_ITEMS: MainNavItem[] = [
  CASES_NAV_ITEM,
  { href: "/hub", labelKey: "hub", icon: Layers },
  { href: "/settings", labelKey: "settings", icon: Settings },
];

export const HUB_NAV_ITEMS: MainNavItem[] = [
  { href: "/hub", labelKey: "hub", icon: Layers },
  CASES_NAV_ITEM,
  { href: "/settings", labelKey: "settings", icon: Settings },
];
