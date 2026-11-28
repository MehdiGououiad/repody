import type { FraudAnalysis, FraudAnalysisListResponse, FraudListParams } from "./types";

async function extractErrorDetail(response: Response): Promise<string> {
  try {
    const body = (await response.json()) as { detail?: unknown };
    if (typeof body.detail === "string" && body.detail.trim()) return body.detail;
  } catch {
    // Ignore non-JSON error body.
  }
  return `HTTP ${response.status}`;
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
  const url = qs ? `/api/fraud/v1/analyses?${qs}` : "/api/fraud/v1/analyses";
  const response = await fetch(url, { cache: "no-store", signal });
  if (!response.ok) {
    throw new Error(await extractErrorDetail(response));
  }
  return (await response.json()) as FraudAnalysisListResponse;
}

export async function analyzeDocument(
  files: readonly File[],
  options?: { extractedDataJson?: string; caseId?: string },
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

  const response = await fetch("/api/fraud/v1/analyses", {
    method: "POST",
    body: form,
  });
  if (!response.ok) {
    throw new Error(await extractErrorDetail(response));
  }
  return (await response.json()) as FraudAnalysis;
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
