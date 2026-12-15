import type { ProblemDetails } from "@/lib/api/generated/core/model";

/** Parse RFC 9457 Problem Details (`detail`/`title`) or FastAPI validation error bodies. */
export function apiErrorMessage(body: unknown): string {
  if (typeof body === "string") {
    try {
      return apiErrorMessage(JSON.parse(body));
    } catch {
      return body.trim();
    }
  }
  if (!body || typeof body !== "object") return "";
  const record = body as { detail?: unknown; title?: unknown };
  if (typeof record.detail === "string" && record.detail.trim()) return record.detail.trim();
  if (Array.isArray(record.detail)) {
    return record.detail
      .map((error: { msg?: string; loc?: unknown[] }) => {
        const loc = error.loc?.filter(Boolean).join(".");
        return loc ? `${loc}: ${error.msg}` : String(error.msg);
      })
      .join("; ");
  }
  if (typeof record.title === "string" && record.title.trim()) return record.title.trim();
  return "";
}

/** A failed API call, with its HTTP status so callers can tell 402/404 from outages. */
export class ApiError extends Error {
  readonly status: number;
  /** Core's name for a failure the app words itself, with the values of the sentence. */
  readonly code: ProblemDetails["code"];
  readonly params: ProblemDetails["params"];

  constructor(message: string, status: number, problem?: Pick<ProblemDetails, "code" | "params">) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.code = problem?.code;
    this.params = problem?.params;
  }
}

/** 429, 5xx or a dropped connection: worth asking again. */
export function isTransientApiError(error: unknown): boolean {
  if (!(error instanceof ApiError)) return true;
  return error.status === 429 || error.status >= 500;
}
