import { getSessionCookie } from "better-auth/cookies";
import type { NextRequest } from "next/server";
import { NextResponse } from "next/server";
import { isOidcEnabled } from "@/lib/auth/oidc-config";
import { appUrl, isPublicPage } from "@/lib/auth/public-paths";
import { withSetCookies } from "@/lib/auth/request-cookies";
import { accessToken } from "@/lib/auth/server";

const oidcEnabled = isOidcEnabled();

function redirectToLogin(request: NextRequest): NextResponse {
  const login = appUrl("/login", request.url);
  const callback = `${request.nextUrl.pathname}${request.nextUrl.search}`;
  login.searchParams.set("callbackUrl", callback);
  return NextResponse.redirect(login);
}

/**
 * Next.js 16 Proxy, in front of every page:
 * - Without a session cookie, goes to `/login?callbackUrl=…` before any route resolves.
 * - Refreshes an expiring Keycloak token here, the one place a page request can save cookies:
 *   the page then renders with the new cookies and never spends the refresh token again.
 *   Without a usable token, `/logout` clears the session (no redirect loop through `/login`).
 * - Forwards `x-repody-path` so Server Components know where to come back.
 * Access is still checked next to the data (`verifySession`, the BFF route).
 */
export default async function proxy(request: NextRequest): Promise<NextResponse> {
  const requestHeaders = new Headers(request.headers);
  requestHeaders.set("x-repody-path", `${request.nextUrl.pathname}${request.nextUrl.search}`);

  if (!oidcEnabled) return NextResponse.next({ request: { headers: requestHeaders } });
  const path = request.nextUrl.pathname;
  if (isPublicPage(path)) return NextResponse.next({ request: { headers: requestHeaders } });
  if (!getSessionCookie(request)) {
    return redirectToLogin(request);
  }
  const token = await accessToken(request.headers);
  if (!token) {
    const logout = appUrl("/logout", request.url);
    logout.searchParams.set("callbackUrl", `${path}${request.nextUrl.search}`);
    return NextResponse.redirect(logout);
  }
  if (token.setCookies.length === 0) {
    return NextResponse.next({ request: { headers: requestHeaders } });
  }
  const response = NextResponse.next({
    request: { headers: withSetCookies(requestHeaders, token.setCookies) },
  });
  for (const setCookie of token.setCookies) response.headers.append("set-cookie", setCookie);
  return response;
}

export const config = {
  matcher: [
    "/((?!api/|_next/static|_next/image|favicon.ico|.*\\.(?:svg|png|jpg|jpeg|gif|webp|ico)$).*)",
  ],
};
