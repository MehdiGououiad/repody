/** Shared environment & Bugsink-compatible Sentry options (errors only, no traces/sessions). */
export function bugsinkEnvironment(): string {
  return (
    process.env.NEXT_PUBLIC_BUGSINK_ENVIRONMENT?.trim() ||
    process.env.BUGSINK_ENVIRONMENT?.trim() ||
    process.env.NODE_ENV ||
    "development"
  );
}

export function bugsinkDsn(dsn?: string): string | null {
  const resolved = dsn?.trim();
  return resolved ? resolved : null;
}
