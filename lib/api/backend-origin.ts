/**
 * Upstream Core API origin for server-side calls (RSC and `/api/core/*` Route Handler BFF).
 * Prefer `INTERNAL_CORE_API_URL` (in-cluster / Compose DNS) over public/host URLs.
 * Never bake this into `next.config.ts` rewrites — read at runtime only so images stay portable.
 */
function normalizeOrigin(raw: string | undefined): string | null {
  const trimmed = raw?.trim();
  return trimmed ? trimmed.replace(/\/+$/, "") : null;
}

export function coreOrigin(): string {
  return (
    normalizeOrigin(process.env.INTERNAL_CORE_API_URL) ??
    normalizeOrigin(process.env.CORE_API_URL) ??
    "http://127.0.0.1:8100"
  );
}
