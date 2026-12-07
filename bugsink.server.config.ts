import * as Sentry from "@sentry/node";
import { bugsinkDsn, bugsinkEnvironment } from "@/lib/bugsink-sdk-options";

const dsn = bugsinkDsn(process.env.BUGSINK_DSN);

if (dsn) {
  Sentry.init({
    dsn,
    environment: bugsinkEnvironment(),
    sendClientReports: false,
    // No request sessions: Bugsink stores errors only, and tracking them adds `close` listeners
    // to every response.
    integrations: [Sentry.httpIntegration({ sessions: false })],
  });
}
