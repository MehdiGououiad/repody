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

  constructor(message: string, status: number) {
    super(message);
    this.name = "ApiError";
    this.status = status;
  }
}

/** Build an ``ApiError`` from a non-OK ``Response``, reading the body text safely once. */
export async function responseApiError(response: Response): Promise<ApiError> {
  let detail = "";
  try {
    detail = apiErrorMessage(await response.text());
  } catch {
    // Ignore unreadable error bodies.
  }
  return new ApiError(detail || `HTTP ${response.status}`, response.status);
}
