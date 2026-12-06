import "server-only";

import { redirect } from "next/navigation";
import { cache } from "react";
import { coreOrigin } from "@/lib/api/backend-origin";
import { verifySession } from "@/lib/auth/dal";
import { ApiError } from "./api-error";
import type { components } from "./generated/core-schema";

/**
 * Server-side Core API reader for App Router pages:
 * - Returns `null` when Core is unconfigured or the resource does not exist (`404`).
 * - Redirects to `/logout` when the session token is rejected (`401`).
 * - Throws `ApiError` on `5xx` or unexpected errors so route `error.tsx` renders instead of a false `404`.
 */
export async function fetchCoreServer<T>(
  path: string,
  options?: { token?: string | null; timeoutMs?: number },
): Promise<T | null> {
  const origin = coreOrigin();
  if (!origin) return null;
  const token = options?.token !== undefined ? options.token : await verifySession();
  const response = await fetch(`${origin}${path}`, {
    cache: "no-store",
    headers: token ? { Authorization: `Bearer ${token}` } : undefined,
    signal: AbortSignal.timeout(options?.timeoutMs ?? 5_000),
  });
  if (response.status === 401) {
    redirect("/logout");
  }
  if (response.status === 404) {
    return null;
  }
  if (!response.ok) {
    throw new ApiError(`Core request failed (${response.status})`, response.status);
  }
  return (await response.json()) as T;
}

export const fetchCoreActor = cache(() =>
  fetchCoreServer<components["schemas"]["ActorResponse"]>("/v1/platform/me"),
);
