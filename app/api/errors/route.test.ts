import { afterAll, describe, expect, it } from "bun:test";
import * as Sentry from "@sentry/node";
import { POST } from "./route";

const OWN_DSN = "http://publickey@127.0.0.1:9/1";

function envelope(dsn: string): Request {
  const header = JSON.stringify({ dsn, sent_at: new Date().toISOString() });
  const item = JSON.stringify({ type: "event" });
  const body = `${header}\n${item}\n${JSON.stringify({ message: "test" })}\n`;
  return new Request("http://app.test/api/errors", { method: "POST", body });
}

describe("browser error tunnel", () => {
  afterAll(() => {
    delete process.env.BUGSINK_DSN;
  });

  it("accepts and drops reports when Bugsink is not configured", async () => {
    delete process.env.BUGSINK_DSN;
    const res = await POST(envelope(OWN_DSN));
    expect(res.status).toBe(204);
  });

  it("refuses an envelope for another DSN: it is not an open proxy", async () => {
    process.env.BUGSINK_DSN = OWN_DSN;
    Sentry.init({ dsn: OWN_DSN, defaultIntegrations: false });
    const res = await POST(envelope("https://attacker@evil.example/42"));
    expect(res.status).toBeGreaterThanOrEqual(400);
    await Sentry.close();
  });
});
