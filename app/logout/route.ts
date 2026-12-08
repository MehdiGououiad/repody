import { type NextRequest, NextResponse } from "next/server";
import { safeCallbackUrl } from "@/lib/auth/public-paths";
import { auth, oidcEnabled } from "@/lib/auth/server";

const ALLOWED_FETCH_SITES = new Set(["same-origin", "none"]);

/** Keycloak's RP-initiated logout endpoint, on the URL the browser reaches. */
function keycloakLogoutUrl(): string | null {
  const issuer = (process.env.AUTH_KEYCLOAK_ISSUER || process.env.AUTH_KEYCLOAK_INTERNAL_ISSUER)
    ?.trim()
    .replace(/\/$/, "");
  return issuer ? `${issuer}/protocol/openid-connect/logout` : null;
}

/**
 * Ends the session and goes to the login page.
 * - `?callbackUrl=…`: the session expired or the API refused its token (Server Components cannot
 *   clear cookies themselves). Clears the app's cookies; the login page returns there afterwards.
 * - `?sso=1`: the user signed out. Also ends the Keycloak session (OpenID Connect RP-initiated
 *   logout), so the next person on this browser is asked for credentials.
 */
export async function GET(request: NextRequest) {
  const fetchSite = request.headers.get("sec-fetch-site")?.toLowerCase();
  if (fetchSite && !ALLOWED_FETCH_SITES.has(fetchSite)) {
    return NextResponse.json({ detail: "Cross-site logout refused." }, { status: 403 });
  }
  const login = new URL("/login", request.url);
  const callbackUrl = request.nextUrl.searchParams.get("callbackUrl");
  if (callbackUrl) login.searchParams.set("callbackUrl", safeCallbackUrl(callbackUrl));
  if (!oidcEnabled) return NextResponse.redirect(login);

  let destination: URL = login;
  const endSession = request.nextUrl.searchParams.get("sso") === "1" ? keycloakLogoutUrl() : null;
  if (endSession) {
    // The ID token tells Keycloak which session to end without asking the user to confirm.
    const idToken = await auth.api
      .getAccessToken({ body: { useAccountCookie: true }, headers: request.headers })
      .then((tokens) => tokens.idToken)
      .catch(() => undefined);
    const appOrigin = process.env.BETTER_AUTH_URL
      ? new URL(process.env.BETTER_AUTH_URL).origin
      : request.nextUrl.origin;
    destination = new URL(endSession);
    destination.searchParams.set("client_id", process.env.AUTH_KEYCLOAK_ID?.trim() ?? "");
    destination.searchParams.set("post_logout_redirect_uri", `${appOrigin}/login`);
    if (idToken) destination.searchParams.set("id_token_hint", idToken);
  }

  const response = NextResponse.redirect(destination);
  const { headers } = await auth.api
    .signOut({ headers: request.headers, returnHeaders: true })
    .catch(() => ({ headers: new Headers() }));
  for (const setCookie of headers.getSetCookie()) response.headers.append("set-cookie", setCookie);
  return response;
}
