import type { Instrumentation } from "next";

const SAFE_REQUEST_ID = /^[A-Za-z0-9._-]{1,64}$/;

// Every route, and the proxy, runs on Node.js (Next 16): no edge configuration to load.
export async function register() {
  if (process.env.NEXT_RUNTIME === "nodejs") {
    await import("./bugsink.server.config");
  }
}

export const onRequestError: Instrumentation.onRequestError = async (err, request, context) => {
  if (process.env.NEXT_RUNTIME !== "nodejs") return;
  const digest =
    typeof err === "object" && err !== null && "digest" in err && err.digest
      ? String(err.digest)
      : undefined;
  const rawRequestId = request.headers["x-request-id"];
  const candidate = Array.isArray(rawRequestId) ? rawRequestId[0] : rawRequestId;
  const requestId =
    typeof candidate === "string" && SAFE_REQUEST_ID.test(candidate.trim())
      ? candidate.trim()
      : undefined;

  // One structured JSON log for Loki; when BUGSINK_DSN is set, Sentry.pinoIntegration forwards
  // this same error-level record to Bugsink without creating a duplicate event.
  const { logger } = await import("@/lib/logger");
  logger.error(
    {
      error: err,
      path: request.path,
      method: request.method,
      routerKind: context.routerKind,
      routePath: context.routePath,
      routeType: context.routeType,
      ...(digest ? { digest } : {}),
      ...(requestId ? { request_id: requestId } : {}),
    },
    "next_request_error",
  );

  if (process.env.BUGSINK_DSN?.trim()) {
    const Sentry = await import("@sentry/node");
    await Sentry.flush(2000);
  }
};
