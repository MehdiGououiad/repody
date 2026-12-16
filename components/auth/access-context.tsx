"use client";

import { createContext, use } from "react";
import type { Access, Permission } from "@/lib/types";

const NO_ACCESS: Access = { subject: null, permissions: [], credits: null };

const AccessContext = createContext<Access>(NO_ACCESS);

/** What the signed-in caller may do (`GET /v1/platform/me`), resolved once by the app shell. */
export const AccessProvider = AccessContext;

/** The caller's user id. */
export function useSubject(): string | null {
  return use(AccessContext).subject;
}

/** Whether the caller has a Core capability (the API enforces again). */
export function useCan(permission: Permission): boolean {
  return use(AccessContext).permissions.includes(permission);
}
