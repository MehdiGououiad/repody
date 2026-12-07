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
 * When Better Auth had to refresh an expired token during an RSC render, redirects through
 * `/api/auth/refresh` so the browser persists the rotated `Set-Cookie` headers.
 * Memoized for one render pass.
 */
export const verifySession = cache(async (): Promise<string | null> => {
  if (!oidcEnabled) return null;
  const reqHeaders = await headers();
  const token = await accessToken(reqHeaders);
  if (!token) redirect("/login");
  if (token.setCookies.length > 0) {
    const nextPath = safeCallbackUrl(reqHeaders.get("x-repody-path"));
    redirect(`/api/auth/refresh?next=${encodeURIComponent(nextPath)}`);
  }
  return token.token;
});
