import { type NextRequest, NextResponse } from "next/server";
import { coreOrigin } from "@/lib/api/backend-origin";
import { appUrl, safeCallbackUrl } from "@/lib/auth/public-paths";
import { accessToken, clearSessionAndRedirectToLogin, oidcEnabled } from "@/lib/auth/server";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

async function isTokenRejectedByCore(token: string): Promise<boolean> {
  try {
    const res = await fetch(new URL("/v1/platform/me", coreOrigin()), {
      headers: { authorization: `Bearer ${token}` },
      cache: "no-store",
      signal: AbortSignal.timeout(5_000),
    });
    return res.status === 401;
  } catch {
    return false;
  }
}

/**
 * Refreshes an expired Keycloak access token inside a Route Handler so Better Auth's rotated
 * `Set-Cookie` headers are persisted by the browser (Server Components cannot write cookies).
 * When `?force=1` is set (a Server Component received 401 from Core), verifies the cached token
 * is actually rejected by Core before clearing cookies — keeping cross-site deep links working
 * (`WEB-06`) without allowing arbitrary GET-logout CSRF.
 */
export async function GET(request: NextRequest): Promise<NextResponse> {
  const destination = safeCallbackUrl(request.nextUrl.searchParams.get("next"));
  if (!oidcEnabled) {
    return NextResponse.redirect(appUrl(destination, request.url));
  }
  const refreshed = await accessToken(request.headers);
  if (!refreshed) {
    return clearSessionAndRedirectToLogin(request.headers, request.url, destination);
  }
  if (
    request.nextUrl.searchParams.get("force") === "1" &&
    refreshed.setCookies.length === 0 &&
    (await isTokenRejectedByCore(refreshed.token))
  ) {
    return clearSessionAndRedirectToLogin(request.headers, request.url, destination);
  }
  const response = NextResponse.redirect(appUrl(destination, request.url));
  for (const setCookie of refreshed.setCookies) {
    response.headers.append("set-cookie", setCookie);
  }
  return response;
}
