import {
  BrowserClient,
  defaultStackParser,
  globalHandlersIntegration,
  makeFetchTransport,
  Scope,
} from "@sentry/browser";
import { bugsinkDsn, ERRORS_DSN_META, ERRORS_TUNNEL_PATH } from "@/lib/bugsink-sdk-options";

let clientScope: Scope | null = null;

/** The DSN and environment the server put in the page (app/layout.tsx). */
function pageConfig(): { dsn: string; environment: string } | null {
  if (typeof document === "undefined") return null;
  const meta = document.querySelector<HTMLMetaElement>(`meta[name="${ERRORS_DSN_META}"]`);
  const dsn = bugsinkDsn(meta?.content);
  if (!dsn) return null;
  return { dsn, environment: meta?.dataset.environment || "production" };
}

/**
 * Minimal tree-shaken Sentry browser client for Bugsink (errors only: no tracing, replay,
 * breadcrumbs DOM hooks, or @sentry/nextjs client barrel). Reports go through the app's own
 * origin (`ERRORS_TUNNEL_PATH`); the DSN comes from the page, so it is set at run time.
 */
export function initBrowserErrorReporting(): Scope | null {
  if (clientScope) return clientScope;
  const config = pageConfig();
  if (!config) return null;

  const client = new BrowserClient({
    dsn: config.dsn,
    tunnel: ERRORS_TUNNEL_PATH,
    environment: config.environment,
    transport: makeFetchTransport,
    stackParser: defaultStackParser,
    integrations: [globalHandlersIntegration()],
    sendClientReports: false,
  });
  const scope = new Scope();
  scope.setClient(client);
  client.init();
  clientScope = scope;
  return scope;
}

export function reportClientError(error: unknown, context?: Record<string, unknown>): void {
  const base = initBrowserErrorReporting();
  if (!base) return;
  if (!context) {
    base.captureException(error);
    return;
  }
  const isolated = base.clone();
  isolated.setExtras(context);
  isolated.captureException(error);
}
