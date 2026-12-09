import * as Sentry from "@sentry/node";
import { bugsinkDsn } from "@/lib/bugsink-sdk-options";

// The browser's error reports (lib/report-error.ts). `handleTunnelRequest` forwards only the
// envelope body, and only for this server's DSN, so the route is not an open proxy.
export function POST(request: Request): Promise<Response> | Response {
  if (!bugsinkDsn(process.env.BUGSINK_DSN)) return new Response(null, { status: 204 });
  return Sentry.handleTunnelRequest(request);
}
