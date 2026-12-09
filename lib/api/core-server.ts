import "server-only";

import { redirect, unstable_rethrow } from "next/navigation";
import createClient from "openapi-fetch";
import { cache } from "react";
import { ApiError } from "@/lib/api/api-error";
import { coreOrigin } from "@/lib/api/backend-origin";
import type { paths } from "@/lib/api/generated/core-schema";
import { verifySession } from "@/lib/auth/dal";
import type {
  Access,
  AccessCredits,
  Actor,
  CoreWorkflow,
  CoreWorkflowSummary,
  Permission,
} from "@/lib/types";

const LOW_BALANCE_THRESHOLD = 20;

function createCoreServerClient(token: string | null) {
  return createClient<paths>({
    baseUrl: coreOrigin(),
    cache: "no-store",
    headers: token ? { Authorization: `Bearer ${token}` } : undefined,
  });
}

/**
 * Request options for a generated Core call from a Server Component: the session's token and a
 * 5 s timeout, e.g. `getFraudAnalysis(id, await coreServerRequest())`.
 */
export async function coreServerRequest(timeoutMs = 5_000): Promise<RequestInit> {
  const token = await verifySession();
  return {
    headers: token ? { Authorization: `Bearer ${token}` } : undefined,
    signal: AbortSignal.timeout(timeoutMs),
  };
}

/**
 * A Server Component's read: `null` on 403 or 404 (the page shows not-found), `/logout` on 401,
 * and any other failure thrown on to the route's `error.tsx`.
 */
export async function readOrNull<T>(request: Promise<T>): Promise<T | null> {
  try {
    return await request;
  } catch (error) {
    if (error instanceof ApiError) {
      if (error.status === 401) redirect("/logout");
      if (error.status === 403 || error.status === 404) return null;
    }
    throw error;
  }
}

/**
 * Server-side Core API reader for App Router Server Components:
 * - Returns `null` on `404` or `403`.
 * - Redirects to `/logout` when the session token is rejected (`401`).
 * - Throws `ApiError` on `5xx` or unexpected failures so route `error.tsx` renders cleanly.
 */
export async function fetchCoreServer<T>(
  path: string,
  options?: { token?: string | null; timeoutMs?: number },
): Promise<T | null> {
  const token = options?.token !== undefined ? options.token : await verifySession();
  const response = await fetch(`${coreOrigin()}${path}`, {
    cache: "no-store",
    headers: token ? { Authorization: `Bearer ${token}` } : undefined,
    signal: AbortSignal.timeout(options?.timeoutMs ?? 5_000),
  });
  if (response.status === 401) {
    redirect("/logout");
  }
  if (response.status === 404 || response.status === 403) {
    return null;
  }
  if (!response.ok) {
    throw new ApiError(`Core request failed (${response.status})`, response.status);
  }
  return (await response.json()) as T;
}

/** Authenticated Core actor capabilities (`GET /v1/platform/me`), memoized per render pass. */
export const fetchCoreActor = cache(async (): Promise<Actor | null> => {
  try {
    return await fetchCoreServer<Actor>("/v1/platform/me");
  } catch (error) {
    unstable_rethrow(error);
    return null;
  }
});

/** Current tenant's credit balance (`GET /v1/credits/usage`), null for unscoped/platform admins. */
export const fetchCoreCredits = cache(async (): Promise<AccessCredits | null> => {
  const actor = await fetchCoreActor();
  if (!actor || actor.can_manage_clients) return null;
  try {
    const token = await verifySession();
    const client = createCoreServerClient(token);
    const { data, response } = await client.GET("/v1/credits/usage", {
      params: { query: { limit: 1, offset: 0 } },
      signal: AbortSignal.timeout(5_000),
    });
    if (response.status === 401) redirect("/logout");
    if (!response.ok || !data?.accounts.length) return null;
    const account = data.accounts[0];
    if (!account || !account.account_id) return null;
    const balance = account.balance ?? 0;
    const held = account.held ?? 0;
    const available = account.available ?? 0;
    return {
      accountId: account.account_id,
      balance,
      held,
      available,
      pagesCharged: account.pages_charged ?? 0,
      low: available <= LOW_BALANCE_THRESHOLD,
    };
  } catch (error) {
    unstable_rethrow(error);
    return null;
  }
});

/** Resolved UI access permissions & tenant credit status for the AppShell and RSC pages. */
export const fetchCoreAccess = cache(async (): Promise<Access> => {
  const [actor, credits] = await Promise.all([fetchCoreActor(), fetchCoreCredits()]);
  if (!actor) {
    return { subject: null, permissions: [], credits: null };
  }
  const permissions: Permission[] = ["workflow:read"];
  if (actor.can_edit_workflows) permissions.push("workflow:write");
  if (actor.can_manage_clients) permissions.push("clients:manage");
  return {
    subject: actor.subject,
    permissions,
    credits,
  };
});

export async function requireCoreAdmin(): Promise<void> {
  // Call fetchCoreServer directly so 5xx Core outages bubble to error.tsx instead of /unauthorized.
  const actor = await fetchCoreServer<Actor>("/v1/platform/me");
  if (!actor?.can_manage_clients) {
    redirect("/unauthorized");
  }
}

export async function listCoreWorkflows(): Promise<CoreWorkflowSummary[]> {
  return (await fetchCoreServer<CoreWorkflowSummary[]>("/v1/workflows")) ?? [];
}

export async function readCoreWorkflow(id: string): Promise<CoreWorkflow | null> {
  return fetchCoreServer<CoreWorkflow>(`/v1/workflows/${encodeURIComponent(id)}`);
}
