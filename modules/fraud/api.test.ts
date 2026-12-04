import { afterEach, expect, it, mock } from "bun:test";
import { analyzeDocument } from "./api";

const realFetch = globalThis.fetch;
const analysesPath = "/api/core/v1/fraud/analyses";
const scansPath = "/api/core/v1/fraud/scans";

afterEach(() => {
  globalThis.fetch = realFetch;
});

it("retries an interrupted submission with the same key and follows the job to its report", async () => {
  const fetchMock = mock(async (_url: string, _options?: RequestInit) => new Response())
    .mockRejectedValueOnce(new TypeError("Connection was interrupted"))
    .mockResolvedValueOnce(Response.json({ id: "scan-1", status: "queued" }, { status: 202 }))
    .mockResolvedValueOnce(
      Response.json({ id: "scan-1", status: "waiting_approval", analysis_id: "report-1" }),
    )
    .mockResolvedValueOnce(Response.json({ id: "report-1", risk_score: 0 }));
  globalThis.fetch = fetchMock as unknown as typeof fetch;

  const report = await analyzeDocument([new File(["a document"], "sample.pdf")]);

  expect(report.id).toBe("report-1");
  expect(fetchMock.mock.calls.map(([url]) => url)).toEqual([
    scansPath,
    scansPath,
    `${scansPath}/scan-1`,
    `${analysesPath}/report-1`,
  ]);
  const firstKey = new Headers(fetchMock.mock.calls[0]?.[1]?.headers).get("Idempotency-Key");
  expect(firstKey).toBeTruthy();
  expect(new Headers(fetchMock.mock.calls[1]?.[1]?.headers).get("Idempotency-Key")).toBe(firstKey);
});
