"use client";

import createClient, { type Middleware } from "openapi-fetch";
import { ApiError, apiErrorMessage } from "@/lib/api/api-error";
import type { paths } from "@/lib/api/generated/core-schema";
import { signOutToLogin } from "@/lib/auth/client";
import { openCredits } from "@/lib/credits/dialog";

let signingOut = false;

/** Sign out once and return to the sign-in page (a 401 from Core). */
export function handleUnauthorized(): void {
  if (typeof window === "undefined") return;
  if (signingOut || window.location.pathname.startsWith("/login")) return;
  signingOut = true;
  signOutToLogin(window.location.pathname + window.location.search);
}

const errorMiddleware: Middleware = {
  async onResponse({ response }) {
    if (response.status === 401) {
      handleUnauthorized();
    } else if (response.status === 402) {
      openCredits();
    }
    return response;
  },
};

/**
 * Typed browser client for Core API routes (`/api/core/v1/*`) backed by `core-schema.d.ts`.
 * Automatically handles `401` sign-out and `402` CreditsDialog triggers.
 */
export const coreClient = createClient<paths>({
  baseUrl: "/api/core",
  cache: "no-store",
});
coreClient.use(errorMiddleware);

/** Unwrap an `openapi-fetch` `{ data, error, response }` result into `data` or throw `ApiError`. */
export function unwrapCore<T>(result: { data?: T; error?: unknown; response: Response }): T {
  if (!result.response.ok || result.error !== undefined) {
    const detail = apiErrorMessage(result.error);
    throw new ApiError(detail || `HTTP ${result.response.status}`, result.response.status);
  }
  return result.data as T;
}
