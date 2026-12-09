import "server-only";

import pino from "pino";

/**
 * The web server's structured logs, in the Python services' shape (structlog): one JSON line on
 * stdout with `event`, `level`, `logger` and `timestamp`, read by Alloy into Loki. A line at
 * `error` also becomes a Bugsink event (`pinoIntegration` in `bugsink.server.config.ts`), as an
 * error-level log does in the Python services (ADR 012).
 */
export const logger = pino({
  base: { logger: "web" },
  messageKey: "event",
  errorKey: "error",
  timestamp: () => `,"timestamp":"${new Date().toISOString()}"`,
  formatters: { level: (label) => ({ level: label }) },
});
