import { coreClient, coreFetch, unwrapCore } from "@/lib/api/core-client";
import type { CoreSchema } from "@/lib/types";
import type { FraudAnalysis, FraudAnalysisListResponse, FraudListParams } from "./types";

const ANALYSES_PATH = "/api/core/v1/fraud/analyses";
const SCANS_PATH = "/api/core/v1/fraud/scans";
const SCAN_WAIT_TIMEOUT_MS = 5 * 60_000;

type FraudScanJob = CoreSchema["FraudScanJobResponse"];

function requestSignal(timeoutMs: number, signal?: AbortSignal) {
  const timeout = AbortSignal.timeout(timeoutMs);
  return signal ? AbortSignal.any([signal, timeout]) : timeout;
}

function sleep(ms: number, signal?: AbortSignal): Promise<void> {
  return new Promise((resolve, reject) => {
    if (signal?.aborted) {
      reject(signal.reason);
      return;
    }
    const timer = setTimeout(() => {
      signal?.removeEventListener("abort", onAbort);
      resolve();
    }, ms);
    const onAbort = () => {
      clearTimeout(timer);
      reject(signal?.reason);
    };
    signal?.addEventListener("abort", onAbort, { once: true });
  });
}

async function waitForScan(accepted: FraudScanJob, signal?: AbortSignal): Promise<FraudScanJob> {
  const statusUrl = `${SCANS_PATH}/${encodeURIComponent(accepted.id)}`;
  const deadline = Date.now() + SCAN_WAIT_TIMEOUT_MS;
  let current = accepted;
  let interval = 1_000;

  while (current.status === "queued" || current.status === "running") {
    if (Date.now() >= deadline) {
      throw new Error("The scan status could not be confirmed.");
    }
    await sleep(interval, signal);
    signal?.throwIfAborted();
    try {
      const response = await coreFetch(statusUrl, {
        signal: requestSignal(15_000, signal),
      });
      current = (await response.json()) as FraudScanJob;
    } catch (error) {
      if (signal?.aborted) throw error;
      if (error instanceof Error && "status" in error) {
        const status = (error as { status?: number }).status ?? 0;
        if (status > 0 && status < 500 && status !== 429) throw error;
      }
      // Transient 429, 5xx, or network hiccup: back off and retry until deadline.
    }
    interval = Math.min(interval * 2, 5_000);
  }
  return current;
}

export async function listAnalyses(
  params?: FraudListParams,
  signal?: AbortSignal,
): Promise<FraudAnalysisListResponse> {
  return unwrapCore(
    await coreClient.GET("/v1/fraud/analyses", {
      params: {
        query: {
          severity: params?.severity ?? undefined,
          requires_four_eyes: params?.requiresFourEyes ?? undefined,
          q: params?.q?.trim() || undefined,
          limit: params?.limit,
          offset: params?.offset,
        },
      },
      signal,
    }),
  );
}

export async function analyzeDocument(
  files: readonly File[],
  options?: { extractedDataJson?: string; caseId?: string; signal?: AbortSignal },
): Promise<FraudAnalysis> {
  const form = new FormData();
  for (const file of files) {
    form.append("files", file);
  }
  if (options?.extractedDataJson?.trim()) {
    form.append("extracted_data", options.extractedDataJson.trim());
  }
  if (options?.caseId?.trim()) {
    form.append("case_id", options.caseId.trim());
  }

  const headers = { "Idempotency-Key": crypto.randomUUID() };
  function submit() {
    options?.signal?.throwIfAborted();
    return coreFetch(SCANS_PATH, {
      method: "POST",
      headers,
      body: form,
      signal: requestSignal(120_000, options?.signal),
    });
  }
  // Retry once on transient connection drop with the same Idempotency-Key.
  const response = await submit().catch((err) => {
    if (options?.signal?.aborted || (err instanceof Error && "status" in err)) throw err;
    return submit();
  });

  const accepted = (await response.json()) as FraudScanJob;
  const job = await waitForScan(accepted, options?.signal);
  if (!job.analysis_id) {
    const detail = job.status === "cancelled" ? "The scan was cancelled." : "The scan failed.";
    throw new Error(job.error ?? detail);
  }
  const report = await coreFetch(`${ANALYSES_PATH}/${encodeURIComponent(job.analysis_id)}`, {
    signal: requestSignal(15_000, options?.signal),
  });
  return (await report.json()) as FraudAnalysis;
}
