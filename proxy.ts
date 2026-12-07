import { getSessionCookie } from "better-auth/cookies";
import type { NextRequest } from "next/server";
import { NextResponse } from "next/server";
import { isOidcEnabled } from "@/lib/auth/oidc-config";
import { isPublicPage } from "@/lib/auth/public-paths";

const oidcEnabled = isOidcEnabled();

function redirectToLogin(request: NextRequest): NextResponse {
  const login = new URL("/login", request.url);
  const callback = `${request.nextUrl.pathname}${request.nextUrl.search}`;
  login.searchParams.set("callbackUrl", callback);
  return NextResponse.redirect(login);
}

/**
 * Thin, synchronous Next.js 16 Proxy (optimistic auth gate only — zero network I/O):
 * - Runs auth-first before any route resolves (prevents unauthenticated 404/entitlement leaks).
 * - Preserves query string on `/login?callbackUrl=...` redirects.
 * - Forwards `x-repody-path` so Server Components can return after a token-refresh redirect.
 * - Real token verification and refresh live in the Data Access Layer (`verifySession`) and
 *   the stateless Route Handler BFF (`app/api/core/[...path]/route.ts`).
 */
export default function proxy(request: NextRequest): NextResponse {
  const requestHeaders = new Headers(request.headers);
  requestHeaders.set("x-repody-path", `${request.nextUrl.pathname}${request.nextUrl.search}`);

  if (!oidcEnabled) return NextResponse.next({ request: { headers: requestHeaders } });
  const path = request.nextUrl.pathname;
  if (isPublicPage(path)) return NextResponse.next({ request: { headers: requestHeaders } });
  if (!getSessionCookie(request)) {
    return redirectToLogin(request);
  }
  return NextResponse.next({ request: { headers: requestHeaders } });
}

export const config = {
  matcher: [
    "/((?!api/|_next/static|_next/image|favicon.ico|.*\\.(?:svg|png|jpg|jpeg|gif|webp|ico)$).*)",
  ],
};
