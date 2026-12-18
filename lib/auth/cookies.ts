import type { NextResponse } from "next/server";

const CANONICAL_AUTH_COOKIES = [
  "better-auth.session_token",
  "better-auth.session_data",
  "better-auth.account_data",
  "__Secure-better-auth.session_token",
  "__Secure-better-auth.session_data",
  "__Secure-better-auth.account_data",
] as const;

const AUTH_COOKIE_PATTERN = /^(?:__Secure-|__Host-)?better-auth\./;
const ALLOWED_FETCH_SITES = new Set(["same-origin"]);

function parseCookieNames(cookieHeader: string | null): string[] {
  if (!cookieHeader) return [];
  const names: string[] = [];
  for (const part of cookieHeader.split(";")) {
    const eq = part.indexOf("=");
    const name = (eq === -1 ? part : part.slice(0, eq)).trim();
    if (name) names.push(name);
  }
  return names;
}

function alreadyClearedNames(response: NextResponse): Set<string> {
  const cleared = new Set<string>();
  for (const header of response.headers.getSetCookie()) {
    const eq = header.indexOf("=");
    if (eq > 0 && /max-age=0/i.test(header)) {
      cleared.add(header.slice(0, eq).trim());
    }
  }
  return cleared;
}

/**
 * Deterministically expire every Better Auth cookie (including chunked `.0`, `.1` cookies and
 * `__Secure-` variants) so logout / session expiry never fails open if `auth.api.signOut` throws
 * or omits `Set-Cookie` headers.
 */
export function expireAuthCookies(
  requestHeaders: Headers,
  response: NextResponse,
  baseUrl?: string,
): void {
  const secureByDefault = Boolean(baseUrl?.trim().startsWith("https://"));
  const cleared = alreadyClearedNames(response);
  const targets = new Set<string>(CANONICAL_AUTH_COOKIES);
  for (const name of parseCookieNames(requestHeaders.get("cookie"))) {
    if (AUTH_COOKIE_PATTERN.test(name)) targets.add(name);
  }
  for (const name of targets) {
    if (cleared.has(name)) continue;
    const secure =
      secureByDefault || name.startsWith("__Secure-") || name.startsWith("__Host-")
        ? "; Secure"
        : "";
    response.headers.append(
      "set-cookie",
      `${name}=; Max-Age=0; Path=/; HttpOnly; SameSite=Lax${secure}`,
    );
  }
}

/**
 * Reject cross-site POST mutations and requests missing both `Origin` and `Sec-Fetch-Site`
 * same-origin browser signals (ASVS 5.0 V3 / V7).
 */
export function isCrossSitePost(
  headers: Headers,
  requestUrl: string,
  configuredBaseUrl?: string,
): boolean {
  const fetchSite = headers.get("sec-fetch-site")?.toLowerCase() ?? null;
  const origin = headers.get("origin");
  if (fetchSite && !ALLOWED_FETCH_SITES.has(fetchSite)) {
    return true;
  }
  if (origin) {
    let expectedOrigin: string;
    try {
      expectedOrigin = configuredBaseUrl
        ? new URL(configuredBaseUrl).origin
        : new URL(requestUrl).origin;
    } catch {
      return true;
    }
    return origin !== expectedOrigin;
  }
  return !fetchSite;
}
