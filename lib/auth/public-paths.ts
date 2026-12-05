export const PUBLIC_PAGE_PATHS = ["/login", "/logout", "/unauthorized"] as const;

/** No session: sign-in itself, the health check, and the site's access requests (checked by the
 * API: anti-robot token, a limit per network, CORS for the site's origin). */
export const PUBLIC_API_PREFIXES = [
  "/api/auth",
  "/api/v1/healthz",
  "/api/core/v1/healthz",
  "/api/v1/access-requests",
] as const;

/** Integration endpoints accept a caller credential without a browser session.
 * IDP checks legacy workflow keys and Core checks Keycloak access tokens and tenant scope. */
const INTEGRATION_ROUTES: ReadonlyArray<{ method: string; path: RegExp }> = [
  { method: "POST", path: /^\/api\/v1\/workflows\/[^/]+\/runs$/ },
  { method: "GET", path: /^\/api\/v1\/runs\/[^/]+$/ },
  { method: "POST", path: /^\/api\/core\/v1\/workflows\/[^/]+\/runs$/ },
  { method: "GET", path: /^\/api\/core\/v1\/pipelines\/[^/]+$/ },
  { method: "GET", path: /^\/api\/core\/v1\/credits\/usage$/ },
  { method: "POST", path: /^\/api\/core\/v1\/credits\/grants$/ },
  { method: "GET", path: /^\/api\/core\/v1\/cases\/[^/]+\/artifacts\/[^/]+$/ },
];

export function acceptsIntegrationCredential(method: string, path: string): boolean {
  return INTEGRATION_ROUTES.some((route) => route.method === method && route.path.test(path));
}

export function isPublicPage(path: string): boolean {
  return PUBLIC_PAGE_PATHS.some((prefix) => path === prefix || path.startsWith(`${prefix}/`));
}

export function isPublicApi(path: string): boolean {
  return PUBLIC_API_PREFIXES.some((prefix) => path === prefix || path.startsWith(`${prefix}/`));
}

const SAME_ORIGIN = "https://same-origin.invalid";

/** Where to go after signing in: a same-origin path from `callbackUrl`, else `/`, which opens the
 * home of the modules this installation runs (`resolveHomeRoute`).
 * The path is resolved as a browser would: URL parsing drops tabs and newlines and reads `\` as
 * `/`, so `/\evil.com` or `/<tab>/evil.com` would leave the site. Only what stays on the origin
 * is kept, in its parsed form. */
export function safeCallbackUrl(raw: string | null | undefined): string {
  if (!raw?.startsWith("/")) return "/";
  try {
    const url = new URL(raw, SAME_ORIGIN);
    if (url.origin !== SAME_ORIGIN) return "/";
    return `${url.pathname}${url.search}${url.hash}`;
  } catch {
    return "/";
  }
}
