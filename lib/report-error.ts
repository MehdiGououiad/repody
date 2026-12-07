import {
  BrowserClient,
  defaultStackParser,
  globalHandlersIntegration,
  makeFetchTransport,
  Scope,
} from "@sentry/browser";
import { bugsinkDsn, bugsinkEnvironment } from "@/lib/bugsink-sdk-options";

let clientScope: Scope | null = null;

/**
 * Minimal tree-shaken Sentry browser client for Bugsink (errors only: no tracing, replay,
 * breadcrumbs DOM hooks, or @sentry/nextjs client barrel).
 */
export function initBrowserErrorReporting(): Scope | null {
  if (clientScope) return clientScope;
  const dsn = bugsinkDsn(process.env.NEXT_PUBLIC_BUGSINK_DSN);
  if (!dsn) return null;

  const client = new BrowserClient({
    dsn,
    environment: bugsinkEnvironment(),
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
