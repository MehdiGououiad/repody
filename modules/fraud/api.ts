import { coreFetch, coreFetchJson } from "@/lib/api/core-fetch";
import { responseApiError } from "@/lib/api/api-error";
import type { components } from "@/lib/api/generated/schema";
import type { FraudAnalysis, FraudAnalysisListResponse, FraudListParams } from "./types";

const ANALYSES_PATH = "/api/core/v1/fraud/analyses";
const SCANS_PATH = "/api/core/v1/fraud/scans";

type FraudScanJob = {
  id: string;
  status:
    | "queued"
    | "running"
    | "waiting_maker"
    | "waiting_checker"
    | "done"
    | "rejected"
    | "failed"
    | "cancelled";
  analysis_id: string | null;
  error: string | null;
};

function requestSignal(timeoutMs: number, signal?: AbortSignal) {
  const timeout = AbortSignal.timeout(timeoutMs);
  return signal ? AbortSignal.any([signal, timeout]) : timeout;
}

async function waitForScan(accepted: FraudScanJob, signal?: AbortSignal): Promise<FraudScanJob> {
  const statusUrl = `${SCANS_PATH}/${encodeURIComponent(accepted.id)}`;
  const deadline = Date.now() + 95 * 60_000;

  async function poll(job: FraudScanJob, interval: number): Promise<FraudScanJob> {
    if (job.status !== "queued" && job.status !== "running") return job;
    if (Date.now() >= deadline) throw new Error("The scan status could not be confirmed.");
    await new Promise((resolve) => setTimeout(resolve, interval));
    signal?.throwIfAborted();
    const status = await fetch(statusUrl, {
      cache: "no-store",
      signal: requestSignal(15_000, signal),
    }).catch(() => null);
    const nextInterval = Math.min(interval * 2, 5_000);
    if (!status || status.status >= 500) return poll(job, nextInterval);
    if (!status.ok) throw await responseApiError(status);
    const updated = (await status.json()) as FraudScanJob;
    return poll(updated, nextInterval);
  }

  return poll(accepted, 1_000);
}

export async function listAnalyses(
  params?: FraudListParams,
  signal?: AbortSignal,
): Promise<FraudAnalysisListResponse> {
  const query = new URLSearchParams();
  if (params?.severity) query.set("severity", params.severity);
  if (params?.requiresFourEyes != null) {
    query.set("requires_four_eyes", String(params.requiresFourEyes));
  }
  if (params?.q?.trim()) query.set("q", params.q.trim());
  if (params?.limit != null) query.set("limit", String(params.limit));
  if (params?.offset != null) query.set("offset", String(params.offset));

  const qs = query.toString();
  const url = qs ? `${ANALYSES_PATH}?${qs}` : ANALYSES_PATH;
  return coreFetchJson<FraudAnalysisListResponse>(url, { signal });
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
    return fetch(SCANS_PATH, {
      method: "POST",
      headers,
      body: form,
      signal: requestSignal(120_000, options?.signal),
    });
  }
  const response = await submit().catch(submit);
  if (!response.ok) {
    throw await responseApiError(response);
  }
  const accepted = (await response.json()) as FraudScanJob;
  const job = await waitForScan(accepted, options?.signal);
  if (!job.analysis_id) {
    const detail = job.status === "cancelled" ? "The scan was cancelled." : "The scan failed.";
    throw new Error(job.error ?? detail);
  }
  const report = await coreFetch(`${ANALYSES_PATH}/${encodeURIComponent(job.analysis_id)}`, {
    cache: "no-store",
    signal: requestSignal(15_000, options?.signal),
  });
  return (await report.json()) as FraudAnalysis;
}

export async function fetchAuditExtractedJson(
  auditId: string,
  signal?: AbortSignal,
): Promise<string | null> {
  try {
    const response = await fetch(`/api/v1/audits/${encodeURIComponent(auditId)}`, {
      cache: "no-store",
      signal,
    });
    if (!response.ok) return null;
    const { documents } = (await response.json()) as components["schemas"]["AuditDetail"];
    const byDocument = new Map<string, Record<string, unknown>>();
    for (const document of documents) {
      const fields = document.fields.filter((field) => field.value != null);
      if (fields.length === 0) continue;

      const label = document.documentType || document.id;
      let key = label;
      for (let index = 2; byDocument.has(key); index++) {
        key = `${label}_${index}`;
      }
      byDocument.set(key, Object.fromEntries(fields.map(({ key: k, value }) => [k, value])));
    }
    if (byDocument.size === 0) return null;
    return JSON.stringify(Object.fromEntries(byDocument), null, 2);
  } catch {
    return null;
  }
}
