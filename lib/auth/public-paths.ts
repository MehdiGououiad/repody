export const PUBLIC_PAGE_PATHS = ["/login", "/logout", "/unauthorized"] as const;

/** Public Core API paths forwarded without a user session (health checks + site access form). */
export const PUBLIC_CORE_API_PREFIXES = ["/v1/healthz", "/v1/access-requests"] as const;

export function isPublicPage(path: string): boolean {
  return PUBLIC_PAGE_PATHS.some((prefix) => path === prefix || path.startsWith(`${prefix}/`));
}

export function isPublicCorePath(upstreamPath: string): boolean {
  return PUBLIC_CORE_API_PREFIXES.some(
    (prefix) => upstreamPath === prefix || upstreamPath.startsWith(`${prefix}/`),
  );
}

const SAME_ORIGIN = "https://same-origin.invalid";

/**
 * Where to go after signing in: a same-origin path from `callbackUrl`, else `/`, which opens the
 * home of the modules this installation runs (`resolveHomeRoute`).
 * URL parsing drops tabs/newlines and reads `\` as `/`, so `/\evil.com` or `/<tab>/evil.com`
 * cannot leave the site.
 */
const LOOP_CALLBACK_PREFIXES = ["/login", "/logout", "/api/auth/refresh"] as const;

export function safeCallbackUrl(raw: string | null | undefined): string {
  if (!raw?.startsWith("/")) return "/";
  try {
    const url = new URL(raw, SAME_ORIGIN);
    if (url.origin !== SAME_ORIGIN) return "/";
    if (
      LOOP_CALLBACK_PREFIXES.some(
        (prefix) => url.pathname === prefix || url.pathname.startsWith(`${prefix}/`),
      )
    ) {
      return "/";
    }
    return `${url.pathname}${url.search}${url.hash}`;
  } catch {
    return "/";
  }
}
