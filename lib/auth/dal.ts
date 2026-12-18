import "server-only";

import { headers } from "next/headers";
import { redirect } from "next/navigation";
import { cache } from "react";
import { safeCallbackUrl } from "@/lib/auth/public-paths";
import { accessToken, oidcEnabled } from "@/lib/auth/server";

/**
 * The Data Access Layer's session check (Next.js authentication guide): every server-side read
 * of the API calls it, so access is checked next to the data, not only by the proxy. Returns the
 * session's Keycloak token (null when sign-in is off); without a session, goes to the login page.
 * The proxy refreshes an expiring token before the page renders. If it expired in between (a
 * few seconds), redirects through `/api/auth/refresh` so the browser keeps the rotated cookies.
 * Memoized for one render pass.
 */
export const verifySession = cache(async (): Promise<string | null> => {
  if (!oidcEnabled) return null;
  const reqHeaders = await headers();
  const token = await accessToken(reqHeaders);
  const nextPath = safeCallbackUrl(reqHeaders.get("x-repody-path"));
  // No usable token (e.g. Keycloak's idle timeout ended its session): route through
  // `/api/auth/refresh` which clears dead cookies and redirects to `/login?callbackUrl=…`
  // without colliding with `/logout`'s cross-site guard on external deep links (`WEB-06`).
  if (!token) redirect(`/api/auth/refresh?next=${encodeURIComponent(nextPath)}`);
  if (token.setCookies.length > 0) {
    redirect(`/api/auth/refresh?next=${encodeURIComponent(nextPath)}`);
  }
  return token.token;
});
