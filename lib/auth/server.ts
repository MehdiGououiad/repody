import "server-only";

import { betterAuth } from "better-auth";
import { nextCookies } from "better-auth/next-js";
import { genericOAuth, keycloak as keycloakProvider } from "better-auth/plugins/generic-oauth";
import { NextResponse } from "next/server";
import type { Account } from "@/lib/auth/account";
import { expireAuthCookies } from "@/lib/auth/cookies";
import { isOidcEnabled, keycloakIssuer } from "@/lib/auth/oidc-config";
import { appUrl, safeCallbackUrl } from "@/lib/auth/public-paths";
import { logger } from "@/lib/logger";

/**
 * Sign-in with Keycloak through Better Auth, stateless: no database. The session and the
 * Keycloak tokens live in encrypted cookies; Better Auth refreshes the access token when it is
 * about to expire (`accessToken`). https://www.better-auth.com/docs/concepts/session-management
 *
 * Every endpoint comes from Keycloak's discovery document. The server may fetch it in-cluster
 * (AUTH_KEYCLOAK_INTERNAL_ISSUER); Keycloak then names its server-to-server endpoints on that
 * host and the browser ones on its public URL (hostname v2, KC_HOSTNAME_BACKCHANNEL_DYNAMIC).
 */
const keycloak = {
  issuer: keycloakIssuer(),
  clientId: process.env.AUTH_KEYCLOAK_ID?.trim(),
  clientSecret: process.env.AUTH_KEYCLOAK_SECRET,
};

/** Sign-in is on when Keycloak and the session secret are set, unless the API runs without it. */
export const oidcEnabled = isOidcEnabled();

// Aligned with Keycloak's ssoSessionMaxLifespan (10h) instead of a 7-day stateless cookie.
const SESSION_SECONDS = 10 * 60 * 60;
const KEYCLOAK = "keycloak";

export const auth = betterAuth({
  appName: "Repody",
  secret: process.env.BETTER_AUTH_SECRET,
  baseURL: process.env.BETTER_AUTH_URL,
  session: {
    expiresIn: SESSION_SECONDS,
    // Without a database the encrypted cookie is the session; it renews itself before expiry.
    cookieCache: { enabled: true, strategy: "jwe", maxAge: SESSION_SECONDS, refreshCache: true },
  },
  account: { storeStateStrategy: "cookie", storeAccountCookie: true },
  // The server reads tokens through `auth.api`; over HTTP these would give any same-origin script
  // the Keycloak access and refresh tokens.
  disabledPaths: ["/get-access-token", "/refresh-token"],
  // Sign-in errors come back to the login page as `?error=<code>`.
  onAPIError: { errorURL: "/login" },
  plugins: [
    ...(oidcEnabled && keycloak.issuer && keycloak.clientId
      ? [
          genericOAuth({
            config: [
              keycloakProvider({
                issuer: keycloak.issuer,
                clientId: keycloak.clientId,
                clientSecret: keycloak.clientSecret,
                pkce: true,
              }),
            ],
          }),
        ]
      : []),
    nextCookies(), // Server actions can set the session cookies.
  ],
});

/**
 * The address of Keycloak's sign-in page. `params` go to its authorization endpoint, such as
 * `ui_locales`, or `kc_action` for a page of the account
 * (https://www.keycloak.org/docs/latest/server_admin/#con-aia_server_administration_guide).
 */
export async function keycloakUrl(
  callbackURL: string,
  params: Record<string, string>,
  requestHeaders: Headers,
): Promise<string> {
  const { url } = await auth.api.signInSocial({
    body: { provider: KEYCLOAK, callbackURL, errorCallbackURL: "/login", additionalParams: params },
    headers: requestHeaders,
  });
  if (!url) throw new Error("Keycloak sign-in did not return an authorization URL.");
  return url;
}

/** The signed-in user's session, or null (also when sign-in is off). */
export async function session(headers: Headers) {
  if (!oidcEnabled) return null;
  return auth.api.getSession({ headers }).catch((error: unknown) => {
    logAuthFailure("auth_session_unreadable", error);
    return null;
  });
}

type AccessToken = { token: string; setCookies: string[] } | null;

// Keycloak rotates the refresh token and accepts each one only a few times
// (`refreshTokenMaxReuse`): requests that arrive together with the same cookies share one refresh.
const inFlight = new Map<string, Promise<AccessToken>>();

/**
 * A valid Keycloak access token for the request's session, refreshed if it was about to expire,
 * with the cookies that carry the refreshed tokens (`setCookies`, empty when nothing changed).
 * Null without a usable session. Pages get theirs refreshed by the proxy, which can save cookies.
 */
export function accessToken(headers: Headers): Promise<AccessToken> {
  if (!oidcEnabled) return Promise.resolve(null);
  const key = headers.get("cookie");
  if (!key) return Promise.resolve(null);
  const existing = inFlight.get(key);
  if (existing) return existing;
  const pending = readAccessToken(headers).finally(() => inFlight.delete(key));
  inFlight.set(key, pending);
  return pending;
}

async function readAccessToken(headers: Headers): Promise<AccessToken> {
  try {
    const { headers: responseHeaders, response } = await auth.api.getAccessToken({
      body: { useAccountCookie: true }, // the Keycloak tokens in the encrypted account cookie
      headers,
      returnHeaders: true,
    });
    if (!response.accessToken) return null;
    return { token: response.accessToken, setCookies: responseHeaders.getSetCookie() };
  } catch (error) {
    // An expired or reused refresh token ends the session; the user signs in again.
    logAuthFailure("auth_token_refresh_failed", error);
    return null;
  }
}

function logAuthFailure(event: string, error: unknown): void {
  logger.warn({ error }, event);
}

/** Who is signed in, as the app shell shows them (their roles come from `GET /v1/me`). */
export async function currentAccount(headers: Headers): Promise<Account | null> {
  const current = await session(headers);
  if (!current) return null;
  return { name: current.user.name || null, email: current.user.email || null };
}

/**
 * Clear Better Auth's session cookies on `response`, always appending deterministic fallback
 * expirations if `auth.api.signOut` fails or omits chunked/`__Secure-` cookies.
 */
export async function clearAuthCookies(
  requestHeaders: Headers,
  response: NextResponse,
): Promise<void> {
  try {
    const { headers } = await auth.api.signOut({ headers: requestHeaders, returnHeaders: true });
    for (const setCookie of headers.getSetCookie()) {
      response.headers.append("set-cookie", setCookie);
    }
  } catch (error: unknown) {
    logAuthFailure("auth_signout_fallback", error);
  }
  expireAuthCookies(requestHeaders, response, process.env.BETTER_AUTH_URL);
  response.headers.set("cache-control", "no-store");
}

/**
 * Clear Better Auth's session cookies directly and redirect to `/login?callbackUrl=…`.
 * Used by Proxy and `/api/auth/refresh` when a Keycloak refresh token expires, so a cross-site
 * navigation never bounces through `/logout` and hits its Fetch Metadata CSRF guard.
 */
export async function clearSessionAndRedirectToLogin(
  requestHeaders: Headers,
  requestUrl: string,
  callbackUrl: string,
): Promise<NextResponse> {
  const login = appUrl("/login", requestUrl);
  login.searchParams.set("callbackUrl", safeCallbackUrl(callbackUrl));
  const response = NextResponse.redirect(login);
  await clearAuthCookies(requestHeaders, response);
  return response;
}
