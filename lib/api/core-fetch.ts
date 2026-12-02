"use client";

import { signOutToLogin } from "@/lib/auth/client";
import { responseApiError } from "./api-error";

let signingOut = false;

function handleUnauthorized(): void {
  if (typeof window === "undefined") return;
  if (signingOut || window.location.pathname.startsWith("/login")) return;
  signingOut = true;
  void signOutToLogin(window.location.pathname + window.location.search);
}

/**
 * Browser fetch wrapper for Core-backed routes (`/api/core/v1/*`).
 * Signs out cleanly on `401` (matching `browserFetch`) and throws a typed `ApiError`
 * with FastAPI detail messages on non-OK responses.
 */
export async function coreFetch(input: string, init?: RequestInit): Promise<Response> {
  const response = await fetch(input, init);
  if (response.status === 401) {
    handleUnauthorized();
  }
  if (!response.ok) {
    throw await responseApiError(response);
  }
  return response;
}

export async function coreFetchJson<T>(input: string, init?: RequestInit): Promise<T> {
  const response = await coreFetch(input, { cache: "no-store", ...init });
  return (await response.json()) as T;
}
