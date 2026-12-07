"use client";

import createClient, { type Middleware } from "openapi-fetch";
import createReactQueryClient from "openapi-react-query";
import { ApiError, apiErrorMessage, responseApiError } from "@/lib/api/api-error";
import type { paths } from "@/lib/api/generated/core-schema";
import { signOutToLogin } from "@/lib/auth/client";
import { openCredits } from "@/lib/credits/dialog";

let signingOut = false;

function handleUnauthorized(): void {
  if (typeof window === "undefined") return;
  if (signingOut || window.location.pathname.startsWith("/login")) return;
  signingOut = true;
  void signOutToLogin(window.location.pathname + window.location.search);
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

/** React Query hooks bound directly to Core's OpenAPI paths. */
export const $core = createReactQueryClient(coreClient);

/** Unwrap an `openapi-fetch` `{ data, error, response }` result into `data` or throw `ApiError`. */
export function unwrapCore<T>(result: { data?: T; error?: unknown; response: Response }): T {
  if (!result.response.ok || result.error !== undefined) {
    const detail = apiErrorMessage(result.error);
    throw new ApiError(detail || `HTTP ${result.response.status}`, result.response.status);
  }
  return result.data as T;
}

/**
 * Raw browser fetch wrapper for multipart uploads and binary responses on `/api/core/v1/*`.
 * Triggers the same `401` sign-out, `402` CreditsDialog, and `ApiError` handling as `coreClient`.
 */
export async function coreFetch(input: string, init?: RequestInit): Promise<Response> {
  const response = await fetch(input, { cache: "no-store", ...init });
  if (response.status === 401) {
    handleUnauthorized();
  } else if (response.status === 402) {
    openCredits();
  }
  if (!response.ok) {
    throw await responseApiError(response);
  }
  return response;
}
