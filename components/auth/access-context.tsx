"use client";

import { createContext, use } from "react";
import { MAIN_NAV_ITEMS } from "@/lib/navigation";
import type { Access, Permission } from "@/lib/types";

const NO_ACCESS: Access = { roles: [], permissions: [], credits: null };

type ShellAccess = Access & { coreWorkflows?: { canEdit: boolean } };
const AccessContext = createContext<ShellAccess>(NO_ACCESS);

/** What the signed-in caller may do (`GET /v1/me`), resolved once by the app shell. */
export const AccessProvider = AccessContext;

/** Whether the caller may do it (the API checks again). */
export function useCan(permission: Permission): boolean {
  return use(AccessContext).permissions.includes(permission);
}

export function useCanCreateWorkflow() {
  const { permissions, coreWorkflows } = use(AccessContext);
  return Boolean(coreWorkflows?.canEdit) || permissions.includes("workflow:write");
}

export function useNavItems() {
  const { permissions, coreWorkflows } = use(AccessContext);
  return MAIN_NAV_ITEMS.filter(
    (item) =>
      !item.permission ||
      permissions.includes(item.permission) ||
      (item.permission === "workflow:read" && coreWorkflows),
  );
}
