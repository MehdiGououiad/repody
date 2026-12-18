import { afterEach, expect, it, mock } from "bun:test";
import { MutationObserver, QueryClient, type QueryState } from "@tanstack/react-query";
import { ApiError, isTransientApiError } from "@/lib/api/api-error";
import { coreFetch } from "@/lib/api/core-fetch";
import { readSessionSlot } from "@/lib/hooks/use-session-storage";
import type { FraudScanJobResponse } from "@/lib/api/generated/core/model";
import {
  fraudScanMutationOptions,
  fraudScanPollInterval,
  writeActiveFraudScan,
} from "./use-fraud-scan";

const realFetch = globalThis.fetch;
const scansPath = "/v1/fraud/scans";

afterEach(() => {
  globalThis.fetch = realFetch;
});

function submitWith(fetchMock: ReturnType<typeof mock>) {
  globalThis.fetch = fetchMock as unknown as typeof fetch;
  const observer = new MutationObserver(new QueryClient(), fraudScanMutationOptions);
  return observer.mutate({
    body: { files: [new File(["a document"], "sample.pdf")] },
    idempotencyKey: "key-1",
    recovering: false,
  });
}

it("sends an interrupted upload once more with the same Idempotency-Key", async () => {
  const fetchMock = mock(async (_url: string, _init?: RequestInit) => new Response())
    .mockRejectedValueOnce(new TypeError("Connection was interrupted"))
    .mockResolvedValueOnce(Response.json({ id: "scan-1", status: "queued" }, { status: 202 }));

  const job = await submitWith(fetchMock);

  expect(job.id).toBe("scan-1");
  expect(fetchMock).toHaveBeenCalledTimes(2);
  for (const [url] of fetchMock.mock.calls) expect(url).toEndWith(scansPath);
  for (const [, init] of fetchMock.mock.calls) {
    expect(new Headers(init?.headers).get("Idempotency-Key")).toBe("key-1");
  }
});

it("does not resend an upload Core refused", async () => {
  const fetchMock = mock(async () => Response.json({ detail: "No credits" }, { status: 402 }));

  await expect(submitWith(fetchMock)).rejects.toBeInstanceOf(ApiError);
  expect(fetchMock).toHaveBeenCalledTimes(1);
});

function state(
  status: FraudScanJobResponse["status"],
  dataUpdateCount: number,
  dataUpdatedAt: number,
): QueryState<FraudScanJobResponse, unknown> {
  const data = { id: "scan-1", status } as FraudScanJobResponse;
  return { data, dataUpdateCount, dataUpdatedAt, errorUpdatedAt: 0 } as QueryState<
    FraudScanJobResponse,
    unknown
  >;
}

it("polls a running job with a backoff up to 5 s", () => {
  expect([0, 1, 2, 3, 6].map((n) => fraudScanPollInterval(state("running", n, 1_000), 0))).toEqual([
    1_000, 2_000, 4_000, 5_000, 5_000,
  ]);
});

it("stops polling when the job ends or after 5 minutes", () => {
  expect(fraudScanPollInterval(state("done", 2, 1_000), 0)).toBe(false);
  expect(fraudScanPollInterval(state("failed", 2, 1_000), 0)).toBe(false);
  expect(fraudScanPollInterval(state("queued", 40, 300_000), 0)).toBe(false);
});

it("stops polling denied jobs but keeps recovering temporary outages", () => {
  const running = state("running", 1, 1000);
  for (const status of [401, 402, 403, 404]) {
    expect(fraudScanPollInterval({ ...running, error: new ApiError("Denied", status) }, 0)).toBe(
      false,
    );
  }
  for (const status of [429, 503]) {
    expect(fraudScanPollInterval({ ...running, error: new ApiError("Busy", status) }, 0)).toBe(
      2000,
    );
  }
  // Persistent transient errors back off via errorUpdateCount and stop at WAIT_TIMEOUT_MS (WEB-02).
  const transient = {
    data: undefined,
    dataUpdateCount: 0,
    dataUpdatedAt: 0,
    error: new ApiError("Unavailable", 503),
    errorUpdateCount: 3,
    errorUpdatedAt: 10_000,
  } as QueryState<FraudScanJobResponse, unknown>;
  expect(fraudScanPollInterval(transient, 1_000)).toBe(5_000);
  expect(fraudScanPollInterval({ ...transient, errorUpdatedAt: 301_000 }, 1_000)).toBe(false);
});

it("classifies network failures, 429 and 5xx as transient API errors", () => {
  expect(isTransientApiError(new TypeError("Failed to fetch"))).toBe(true);
  expect(isTransientApiError(new ApiError("Busy", 429))).toBe(true);
  expect(isTransientApiError(new ApiError("Unavailable", 503))).toBe(true);
  expect(isTransientApiError(new ApiError("Not found", 404))).toBe(false);
  expect(isTransientApiError(new ApiError("Forbidden", 403))).toBe(false);
});

it("persists and clears the accepted scan ID in sessionStorage", () => {
  const store = new Map<string, string>();
  const prevWindow = globalThis.window;
  const prevStorage = globalThis.sessionStorage;
  try {
    Object.defineProperty(globalThis, "window", { value: {}, configurable: true });
    Object.defineProperty(globalThis, "sessionStorage", {
      value: {
        getItem: (key: string) => store.get(key) ?? null,
        setItem: (key: string, value: string) => {
          store.set(key, value);
        },
        removeItem: (key: string) => {
          store.delete(key);
        },
      },
      configurable: true,
    });
    expect(readSessionSlot("repody.activeFraudScan")).toBeNull();
    writeActiveFraudScan("scan-42");
    expect(readSessionSlot("repody.activeFraudScan")).toBe("scan-42");
    writeActiveFraudScan(null);
    expect(readSessionSlot("repody.activeFraudScan")).toBeNull();
  } finally {
    Object.defineProperty(globalThis, "window", { value: prevWindow, configurable: true });
    Object.defineProperty(globalThis, "sessionStorage", {
      value: prevStorage,
      configurable: true,
    });
  }
});

it("turns empty or truncated JSON error responses into ApiError instead of SyntaxError", async () => {
  globalThis.fetch = mock(
    async () =>
      new Response("", {
        status: 502,
        headers: { "content-type": "application/json" },
      }),
  ) as unknown as typeof fetch;

  await expect(coreFetch("/v1/cases")).rejects.toMatchObject({
    name: "ApiError",
    status: 502,
  });

  globalThis.fetch = mock(
    async () =>
      new Response("{truncated", {
        status: 400,
        headers: { "content-type": "application/problem+json" },
      }),
  ) as unknown as typeof fetch;

  await expect(coreFetch("/v1/cases")).rejects.toMatchObject({
    name: "ApiError",
    status: 400,
  });
});
