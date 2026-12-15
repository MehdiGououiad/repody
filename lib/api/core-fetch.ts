import { ApiError, apiErrorMessage } from "@/lib/api/api-error";
import type { ProblemDetails } from "@/lib/api/generated/core/model";
import { coreOrigin } from "@/lib/api/backend-origin";

/**
 * The one function every generated Core call goes through (Orval's mutator, ADR 016).
 *
 * In the browser it calls the app's `/api/core` proxy, which adds the session's token. On the
 * server it calls Core directly; the caller passes the token (`lib/api/core-server.ts`).
 * A JSON response returns its body; another content type returns a `Blob`. An error response
 * throws `ApiError` with its status and the Problem Details message.
 */
export async function coreFetch<T>(url: string, init: RequestInit = {}): Promise<T> {
  const onServer = typeof window === "undefined";
  const response = await fetch(onServer ? `${coreOrigin()}${url}` : `/api/core${url}`, {
    cache: "no-store",
    ...init,
  });
  if (!onServer) browserHooks[response.status]?.();
  const body = await readBody(response);
  if (!response.ok) {
    const message = apiErrorMessage(body) || `HTTP ${response.status}`;
    throw new ApiError(message, response.status, problemOf(body));
  }
  return body as T;
}

function problemOf(body: unknown): Partial<ProblemDetails> | undefined {
  return body && typeof body === "object" ? body : undefined;
}

async function readBody(response: Response): Promise<unknown> {
  if ([204, 205, 304].includes(response.status)) return undefined;
  const type = response.headers.get("content-type") ?? "";
  if (type.includes("json")) {
    const text = await response.text();
    if (!text.trim()) return undefined;
    try {
      return JSON.parse(text) as unknown;
    } catch {
      return text;
    }
  }
  return type.startsWith("text/") ? response.text() : response.blob();
}

/** What the browser does on a status, whatever the call: sign out on 401, offer credits on 402. */
const browserHooks: Partial<Record<number, () => void>> = {};

export function onCoreStatus(status: 401 | 402, hook: () => void): void {
  browserHooks[status] = hook;
}

/** The error every generated call throws (Orval reads this export for the hooks' error type). */
export type ErrorType<_Body> = ApiError;
