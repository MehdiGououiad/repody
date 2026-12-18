import "server-only";

import { headers } from "next/headers";
import { redirect, unstable_rethrow } from "next/navigation";
import { cache } from "react";
import { ApiError } from "@/lib/api/api-error";
import { getCreditUsage } from "@/lib/api/generated/core/credits/credits";
import { getActor } from "@/lib/api/generated/core/platform/platform";
import { verifySession } from "@/lib/auth/dal";
import { safeCallbackUrl } from "@/lib/auth/public-paths";
import type { Access, AccessCredits, Actor } from "@/lib/types";

const LOW_BALANCE_THRESHOLD = 20;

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
      if (error.status === 401) {
        const nextPath = safeCallbackUrl((await headers()).get("x-repody-path"));
        redirect(`/api/auth/refresh?next=${encodeURIComponent(nextPath)}&force=1`);
      }
      if (error.status === 403 || error.status === 404) return null;
    }
    throw error;
  }
}

/** Authenticated Core actor capabilities (`GET /v1/platform/me`), memoized per render pass. */
export const fetchCoreActor = cache(async (): Promise<Actor | null> => {
  try {
    return await readOrNull(getActor(await coreServerRequest()));
  } catch (error) {
    unstable_rethrow(error);
    return null;
  }
});

/** Current tenant's credit balance (`GET /v1/credits/usage`), null for unscoped/platform admins. */
export const fetchCoreCredits = cache(async (): Promise<AccessCredits | null> => {
  const actor = await fetchCoreActor();
  if (!actor || actor.permissions.includes("clients:manage")) return null;
  try {
    const usage = await readOrNull(
      getCreditUsage({ limit: 1, offset: 0 }, await coreServerRequest()),
    );
    const account = usage?.accounts[0];
    if (!account?.account_id) return null;
    return {
      accountId: account.account_id,
      balance: account.balance,
      held: account.held,
      available: account.available,
      pagesCharged: account.pages_charged,
      low: account.available <= LOW_BALANCE_THRESHOLD,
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
  return { subject: actor.subject, permissions: actor.permissions, credits };
});

export async function requireCoreAdmin(): Promise<void> {
  // Not fetchCoreActor: a Core outage (5xx) must reach error.tsx, not /unauthorized.
  const actor = await readOrNull(getActor(await coreServerRequest()));
  if (!actor?.permissions.includes("clients:manage")) {
    redirect("/unauthorized");
  }
}
