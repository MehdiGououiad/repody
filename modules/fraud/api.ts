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

async function extractErrorDetail(response: Response): Promise<string> {
  try {
    const body = (await response.json()) as { detail?: unknown };
    if (typeof body.detail === "string" && body.detail.trim()) return body.detail;
  } catch {
    // Ignore non-JSON error body.
  }
  return `HTTP ${response.status}`;
}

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
    if (!status.ok) throw new Error(await extractErrorDetail(status));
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
  if (params?.q?.trim()) query.set("q", params.q.trim());
  if (params?.limit != null) query.set("limit", String(params.limit));
  if (params?.offset != null) query.set("offset", String(params.offset));

  const qs = query.toString();
  const url = qs ? `${ANALYSES_PATH}?${qs}` : ANALYSES_PATH;
  const response = await fetch(url, { cache: "no-store", signal });
  if (!response.ok) {
    throw new Error(await extractErrorDetail(response));
  }
  return (await response.json()) as FraudAnalysisListResponse;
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
    throw new Error(await extractErrorDetail(response));
  }
  const accepted = (await response.json()) as FraudScanJob;
  const job = await waitForScan(accepted, options?.signal);
  if (!job.analysis_id) {
    const detail = job.status === "cancelled" ? "The scan was cancelled." : "The scan failed.";
    throw new Error(job.error ?? detail);
  }
  const report = await fetch(`${ANALYSES_PATH}/${encodeURIComponent(job.analysis_id)}`, {
    cache: "no-store",
    signal: requestSignal(15_000, options?.signal),
  });
  if (!report.ok) throw new Error(await extractErrorDetail(report));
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
    const payload = (await response.json()) as {
      documents?: { fields?: Record<string, unknown> }[];
    };
    const merged: Record<string, unknown> = {};
    for (const doc of payload.documents ?? []) {
      if (doc.fields && typeof doc.fields === "object") {
        Object.assign(merged, doc.fields);
      }
    }
    if (Object.keys(merged).length === 0) return null;
    return JSON.stringify(merged, null, 2);
  } catch {
    return null;
  }
}
