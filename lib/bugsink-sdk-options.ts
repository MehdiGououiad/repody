/** Shared environment & Bugsink-compatible Sentry options (errors only, no traces/sessions). */
export function bugsinkEnvironment(): string {
  return process.env.BUGSINK_ENVIRONMENT?.trim() || process.env.NODE_ENV || "development";
}

export function bugsinkDsn(dsn?: string | null): string | null {
  const resolved = dsn?.trim();
  return resolved ? resolved : null;
}

/**
 * The browser sends its errors to this path on the app's own origin, and the web server forwards
 * them to Bugsink (Sentry's tunnel: https://docs.sentry.io/platforms/javascript/configuration/tunneling/).
 * Bugsink stays on the private network, and ad blockers don't drop the reports.
 */
export const ERRORS_TUNNEL_PATH = "/api/errors";

/** The server puts its DSN in this `<meta>` at request time: the same image serves every stack. */
export const ERRORS_DSN_META = "repody-errors-dsn";
