import type { Instrumentation } from "next";

// Every route, and the proxy, runs on Node.js (Next 16): no edge configuration to load.
export async function register() {
  if (process.env.NEXT_RUNTIME === "nodejs") {
    const { EventEmitter } = await import("node:events");
    EventEmitter.defaultMaxListeners = 20;
    await import("./bugsink.server.config");
  }
}

export const onRequestError: Instrumentation.onRequestError = async (err, request, context) => {
  if (process.env.NEXT_RUNTIME !== "nodejs" || !process.env.BUGSINK_DSN?.trim()) return;
  const Sentry = await import("@sentry/node");
  Sentry.captureException(err, {
    extra: {
      path: request.path,
      method: request.method,
      routerKind: context.routerKind,
      routePath: context.routePath,
      routeType: context.routeType,
    },
  });
};
