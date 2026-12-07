import { getSessionCookie } from "better-auth/cookies";
import type { NextRequest } from "next/server";
import { NextResponse } from "next/server";
import { isPublicPage } from "@/lib/auth/public-paths";

const oidcEnabled = Boolean(
  process.env.AUDIT_OIDC_ENABLED !== "false" &&
  (process.env.AUTH_KEYCLOAK_INTERNAL_ISSUER ?? process.env.AUTH_KEYCLOAK_ISSUER)?.trim() &&
  process.env.AUTH_KEYCLOAK_ID?.trim() &&
  process.env.BETTER_AUTH_SECRET?.trim(),
);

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
 * - Real token verification and refresh live in the Data Access Layer (`verifySession`) and
 *   the stateless Route Handler BFF (`app/api/core/[...path]/route.ts`).
 */
export default function proxy(request: NextRequest): NextResponse {
  if (!oidcEnabled) return NextResponse.next();
  const path = request.nextUrl.pathname;
  if (isPublicPage(path)) return NextResponse.next();
  if (!getSessionCookie(request)) {
    return redirectToLogin(request);
  }
  return NextResponse.next();
}

export const config = {
  matcher: [
    "/((?!api/|_next/static|_next/image|favicon.ico|.*\\.(?:svg|png|jpg|jpeg|gif|webp|ico)$).*)",
  ],
};
