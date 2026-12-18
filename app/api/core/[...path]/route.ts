import { getSessionCookie } from "better-auth/cookies";
import { type NextRequest, NextResponse } from "next/server";
import { coreOrigin } from "@/lib/api/backend-origin";
import { isPublicCorePath } from "@/lib/auth/public-paths";
import { accessToken, oidcEnabled } from "@/lib/auth/server";
import { logger } from "@/lib/logger";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

type TokenResult = Awaited<ReturnType<typeof accessToken>>;

const SAFE_METHODS = new Set(["GET", "HEAD", "OPTIONS"]);
const ALLOWED_FETCH_SITES = new Set(["same-origin"]);
const ALLOWED_REQUEST_HEADERS = new Set([
  "accept",
  "accept-language",
  "content-type",
  "content-length",
  "idempotency-key",
  "x-request-id",
]);
// Public routes are called cross-origin (the marketing site's contact form): Core's CORS
// middleware needs these to recognize and answer the browser's preflight.
const PUBLIC_CORS_REQUEST_HEADERS = new Set([
  "origin",
  "access-control-request-method",
  "access-control-request-headers",
]);
const HOP_BY_HOP = new Set([
  "connection",
  "keep-alive",
  "proxy-authenticate",
  "proxy-authorization",
  "te",
  "trailer",
  "transfer-encoding",
  "upgrade",
  "host",
  "cookie",
  "set-cookie",
]);

function configuredAppOrigin(): string | null {
  try {
    return process.env.BETTER_AUTH_URL ? new URL(process.env.BETTER_AUTH_URL).origin : null;
  } catch {
    return null;
  }
}

function isCrossSiteMutation(request: NextRequest): boolean {
  if (SAFE_METHODS.has(request.method)) return false;
  const fetchSite = request.headers.get("sec-fetch-site")?.toLowerCase() ?? null;
  const origin = request.headers.get("origin");
  if (fetchSite && !ALLOWED_FETCH_SITES.has(fetchSite)) {
    return true;
  }
  if (origin) {
    const expectedOrigin = configuredAppOrigin() ?? request.nextUrl.origin;
    return origin !== expectedOrigin;
  }
  // Require at least one browser same-origin signal on authenticated mutations.
  return !fetchSite;
}

function resolveSessionToken(request: NextRequest): Promise<TokenResult> {
  // accessToken() shares one refresh between requests that carry the same cookies.
  return getSessionCookie(request) ? accessToken(request.headers) : Promise.resolve(null);
}

const SAFE_REQUEST_ID = /^[A-Za-z0-9._-]{1,64}$/;

function resolveRequestId(request: NextRequest): string {
  const incoming = request.headers.get("x-request-id")?.trim() ?? "";
  return SAFE_REQUEST_ID.test(incoming) ? incoming : crypto.randomUUID();
}

function buildUpstreamPath(segments: string[]): string | null {
  if (!segments.length || segments[0] !== "v1") return null;
  if (segments.some((segment) => !segment || segment === "." || segment === "..")) return null;
  return `/${segments.map((segment) => encodeURIComponent(segment)).join("/")}`;
}

async function forwardToCore(
  request: NextRequest,
  context: { params: Promise<{ path: string[] }> },
): Promise<Response> {
  const { path: segments } = await context.params;
  const upstreamPath = buildUpstreamPath(segments);
  if (!upstreamPath) {
    return NextResponse.json({ detail: "Not found." }, { status: 404 });
  }

  const requestId = resolveRequestId(request);
  const publicRoute = isPublicCorePath(upstreamPath);
  let token: TokenResult = null;

  if (oidcEnabled && !publicRoute) {
    if (isCrossSiteMutation(request)) {
      logger.warn(
        {
          path: upstreamPath,
          request_id: requestId,
          origin: request.headers.get("origin"),
          secFetchSite: request.headers.get("sec-fetch-site"),
        },
        "cross_site_request_refused",
      );
      return NextResponse.json({ detail: "Cross-site request refused." }, { status: 403 });
    }
    token = await resolveSessionToken(request);
    if (!token) {
      return NextResponse.json({ detail: "Unauthorized" }, { status: 401 });
    }
  }

  const upstreamHeaders = new Headers();
  for (const [name, value] of request.headers.entries()) {
    const lower = name.toLowerCase();
    if (ALLOWED_REQUEST_HEADERS.has(lower)) {
      upstreamHeaders.set(lower, value);
    } else if (
      !oidcEnabled &&
      process.env.REPODY_OIDC_ENABLED === "false" &&
      lower === "x-dev-user"
    ) {
      upstreamHeaders.set(lower, value);
    } else if (
      publicRoute &&
      (lower === "cf-connecting-ip" || PUBLIC_CORS_REQUEST_HEADERS.has(lower))
    ) {
      upstreamHeaders.set(lower, value);
    }
  }
  upstreamHeaders.set("x-request-id", requestId);
  if (token) {
    upstreamHeaders.set("authorization", `Bearer ${token.token}`);
  }

  const target = new URL(`${upstreamPath}${request.nextUrl.search}`, coreOrigin());
  const hasBody = !SAFE_METHODS.has(request.method) && request.body !== null;

  let upstreamResponse: Response;
  try {
    upstreamResponse = await fetch(target, {
      method: request.method,
      headers: upstreamHeaders,
      body: hasBody ? request.body : undefined,
      // Required by Node/undici when streaming a Request ReadableStream body.
      ...(hasBody ? ({ duplex: "half" } as RequestInit) : {}),
      redirect: "manual",
      cache: "no-store",
      signal: AbortSignal.any([request.signal, AbortSignal.timeout(120_000)]),
    });
  } catch (error) {
    // The reader left the page. Next aborts with its own error, not an AbortError.
    if (request.signal.aborted) {
      return NextResponse.json({ detail: "Request aborted." }, { status: 499 });
    }
    if (error instanceof DOMException && error.name === "TimeoutError") {
      logger.error({ path: upstreamPath, request_id: requestId }, "core_proxy_timeout");
      return NextResponse.json({ detail: "Core request timed out." }, { status: 504 });
    }
    logger.error({ path: upstreamPath, request_id: requestId, error }, "core_proxy_failed");
    return NextResponse.json({ detail: "Core service is unavailable." }, { status: 502 });
  }

  const responseHeaders = new Headers();
  const isCompressed = upstreamResponse.headers.has("content-encoding");
  for (const [name, value] of upstreamResponse.headers.entries()) {
    const lower = name.toLowerCase();
    if (HOP_BY_HOP.has(lower) || lower === "content-encoding") {
      continue;
    }
    if (isCompressed && lower === "content-length") {
      continue;
    }
    responseHeaders.append(name, value);
  }
  for (const setCookie of token?.setCookies ?? []) {
    responseHeaders.append("set-cookie", setCookie);
  }

  return new Response(upstreamResponse.body, {
    status: upstreamResponse.status,
    statusText: upstreamResponse.statusText,
    headers: responseHeaders,
  });
}

export const GET = forwardToCore;
export const POST = forwardToCore;
export const PUT = forwardToCore;
export const PATCH = forwardToCore;
export const DELETE = forwardToCore;
export const HEAD = forwardToCore;
export const OPTIONS = forwardToCore;
