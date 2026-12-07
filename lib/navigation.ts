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

export const MAIN_NAV_ITEMS: MainNavItem[] = [
  { href: "/workflows", labelKey: "workflows", icon: GitBranch, permission: "workflow:read" },
  { href: "/cases", labelKey: "cases", icon: GitCompareArrows },
  { href: "/admin", labelKey: "admin", icon: ShieldCheck, permission: "clients:manage" },
  { href: "/settings", labelKey: "settings", icon: Settings },
];

export const FRAUD_NAV_ITEMS: MainNavItem[] = [
  { href: "/fraud", labelKey: "fraud", icon: ShieldAlert },
  { href: "/cases", labelKey: "cases", icon: GitCompareArrows },
  { href: "/admin", labelKey: "admin", icon: ShieldCheck, permission: "clients:manage" },
  { href: "/settings", labelKey: "settings", icon: Settings },
];

export const CASES_NAV_ITEMS: MainNavItem[] = [
  { href: "/cases", labelKey: "cases", icon: GitCompareArrows },
  { href: "/workflows", labelKey: "workflows", icon: GitBranch, permission: "workflow:read" },
  { href: "/fraud", labelKey: "fraud", icon: ShieldAlert },
  { href: "/admin", labelKey: "admin", icon: ShieldCheck, permission: "clients:manage" },
  { href: "/settings", labelKey: "settings", icon: Settings },
];

export const HUB_NAV_ITEMS: MainNavItem[] = [
  { href: "/hub", labelKey: "hub", icon: Layers },
  { href: "/cases", labelKey: "cases", icon: GitCompareArrows },
  { href: "/workflows", labelKey: "workflows", icon: GitBranch, permission: "workflow:read" },
  { href: "/fraud", labelKey: "fraud", icon: ShieldAlert },
  { href: "/admin", labelKey: "admin", icon: ShieldCheck, permission: "clients:manage" },
  { href: "/settings", labelKey: "settings", icon: Settings },
];
