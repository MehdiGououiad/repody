import "server-only";

import pino from "pino";

/**
 * An error as a log line may show it: its type, message, stack (pino folds the `cause` chain
 * into both), and a code or status. Nothing else: an error can carry response headers with
 * cookies (Better Auth's `APIError`) or a request with a token.
 */
function serializeError(error: unknown) {
  if (!(error instanceof Error)) return { message: String(error) };
  const { type, message, stack } = pino.stdSerializers.err(error);
  const { code, status } = error as { code?: unknown; status?: unknown };
  return { type, message, stack, code, status };
}

/**
 * The web server's structured logs, in the Python services' shape (structlog): one JSON line on
 * stdout with `event`, `level`, `logger` and `timestamp`, read by Alloy into Loki. A line at
 * `error` also becomes a Bugsink event (`pinoIntegration` in `bugsink.server.config.ts`), as an
 * error-level log does in the Python services (ADR 012). Pass an error as `{ error }`.
 */
export const logger = pino({
  base: { logger: "web" },
  messageKey: "event",
  errorKey: "error",
  serializers: { error: serializeError },
  timestamp: () => `,"timestamp":"${new Date().toISOString()}"`,
  formatters: { level: (label) => ({ level: label }) },
});
