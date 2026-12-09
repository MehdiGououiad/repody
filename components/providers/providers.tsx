"use client";

import { QueryClientProvider } from "@tanstack/react-query";
import { ThemeProvider } from "next-themes";
import type { ReactNode } from "react";
import { TimeZoneSync } from "@/components/providers/time-zone-sync";
import { handleUnauthorized } from "@/lib/api/core-client";
import { onCoreStatus } from "@/lib/api/core-fetch";
import { openCredits } from "@/lib/credits/dialog";
import { getQueryClient } from "@/lib/query/get-query-client";

onCoreStatus(401, handleUnauthorized);
onCoreStatus(402, openCredits);

/** Client-side providers: TanStack Query and theme (next-themes). */
export function Providers({ children }: { children: ReactNode }) {
  return (
    <QueryClientProvider client={getQueryClient()}>
      <ThemeProvider attribute="class" defaultTheme="system" enableSystem disableTransitionOnChange>
        <TimeZoneSync />
        {children}
      </ThemeProvider>
    </QueryClientProvider>
  );
}
