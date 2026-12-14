import { type NextRequest, NextResponse } from "next/server";
import { appUrl, safeCallbackUrl } from "@/lib/auth/public-paths";
import { accessToken, clearSessionAndRedirectToLogin, oidcEnabled } from "@/lib/auth/server";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

/**
 * Refreshes an expired Keycloak access token inside a Route Handler so Better Auth's rotated
 * `Set-Cookie` headers are persisted by the browser (Server Components cannot write cookies).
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
  const response = NextResponse.redirect(appUrl(destination, request.url));
  for (const setCookie of refreshed.setCookies) {
    response.headers.append("set-cookie", setCookie);
  }
  return response;
}
