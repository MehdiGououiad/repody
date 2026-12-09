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

/**
 * An absolute URL on the site the browser reaches. Behind a tunnel or ingress, a Route Handler's
 * `request.url` is the server's own address (`https://0.0.0.0:3000` in the image), so a redirect
 * built from it sends the browser nowhere: the public origin comes from `BETTER_AUTH_URL`.
 */
export function appUrl(path: string, requestUrl: string): URL {
  const configured = process.env.BETTER_AUTH_URL?.trim();
  return new URL(path, configured ? new URL(configured).origin : requestUrl);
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
