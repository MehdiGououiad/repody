import * as Sentry from "@sentry/node";
import { bugsinkDsn, bugsinkEnvironment, ERRORS_TUNNEL_PATH } from "@/lib/bugsink-sdk-options";

const dsn = bugsinkDsn(process.env.BUGSINK_DSN);

if (dsn) {
  Sentry.init({
    dsn,
    environment: bugsinkEnvironment(),
    sendClientReports: false,
    // No request sessions: Bugsink stores errors only, and tracking them adds `close` listeners
    // to every response.
    // The browser's reports arrive at app/api/errors/route.ts (`intercept: false`).
    integrations: [
      Sentry.httpIntegration({ sessions: false }),
      Sentry.serveTunnelIntegration({ intercept: false, path: ERRORS_TUNNEL_PATH }),
    ],
  });
}
