"use client";

import { useLayoutEffect } from "react";
import { setSessionScope } from "@/lib/hooks/use-session-storage";

/** Keeps tab-scoped sessionStorage keys isolated per signed-in subject (`WEB-05`). */
export function SessionScopeSync({ subject }: { subject: string | null }) {
  useLayoutEffect(() => {
    setSessionScope(subject);
  }, [subject]);
  return null;
}
