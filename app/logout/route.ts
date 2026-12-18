import { type NextRequest, NextResponse } from "next/server";
import { isCrossSitePost } from "@/lib/auth/cookies";
import { appUrl, safeCallbackUrl } from "@/lib/auth/public-paths";
import {
  accessToken,
  auth,
  clearAuthCookies,
  clearSessionAndRedirectToLogin,
  oidcEnabled,
} from "@/lib/auth/server";

/** Keycloak's RP-initiated logout endpoint, on the URL the browser reaches. */
function keycloakLogoutUrl(): string | null {
  const issuer = (process.env.AUTH_KEYCLOAK_ISSUER || process.env.AUTH_KEYCLOAK_INTERNAL_ISSUER)
    ?.trim()
    .replace(/\/$/, "");
  return issuer ? `${issuer}/protocol/openid-connect/logout` : null;
}

/**
 * Ends the session via CSRF-protected POST and redirects (`303 See Other`) to `/login` or
 * Keycloak's RP-initiated logout endpoint (`?sso=1`).
 */
export async function POST(request: NextRequest) {
  if (isCrossSitePost(request.headers, request.url, process.env.BETTER_AUTH_URL)) {
    return NextResponse.json({ detail: "Cross-site logout refused." }, { status: 403 });
  }
  const login = appUrl("/login", request.url);
  const callbackUrl = request.nextUrl.searchParams.get("callbackUrl");
  if (callbackUrl) login.searchParams.set("callbackUrl", safeCallbackUrl(callbackUrl));
  if (!oidcEnabled) return NextResponse.redirect(login, 303);

  let destination: URL = login;
  const endSession = request.nextUrl.searchParams.get("sso") === "1" ? keycloakLogoutUrl() : null;
  if (endSession) {
    // The ID token tells Keycloak which session to end without asking the user to confirm.
    const idToken = await auth.api
      .getAccessToken({ body: { useAccountCookie: true }, headers: request.headers })
      .then((tokens) => tokens.idToken)
      .catch(() => undefined);
    destination = new URL(endSession);
    destination.searchParams.set("client_id", process.env.AUTH_KEYCLOAK_ID?.trim() ?? "");
    destination.searchParams.set(
      "post_logout_redirect_uri",
      appUrl("/login", request.url).toString(),
    );
    if (idToken) destination.searchParams.set("id_token_hint", idToken);
  }

  const response = NextResponse.redirect(destination, 303);
  await clearAuthCookies(request.headers, response);
  response.headers.set("clear-site-data", '"cache"');
  return response;
}

/**
 * Safe GET handler: never terminates an active session via GET (blocks `<img src="/logout">` CSRF).
 * Only cleans up cookies if the caller already lacks a usable access token.
 */
export async function GET(request: NextRequest) {
  const callbackUrl = safeCallbackUrl(request.nextUrl.searchParams.get("callbackUrl"));
  if (!oidcEnabled) {
    return NextResponse.redirect(appUrl("/login", request.url));
  }
  const token = await accessToken(request.headers);
  if (token) {
    return NextResponse.redirect(appUrl("/", request.url));
  }
  return clearSessionAndRedirectToLogin(request.headers, request.url, callbackUrl);
}
