/** Shared Keycloak OIDC runtime configuration helpers (safe in Proxy and Node runtimes). */

export function keycloakIssuer(): string | undefined {
  const internal = process.env.AUTH_KEYCLOAK_INTERNAL_ISSUER?.trim();
  const publicIssuer = process.env.AUTH_KEYCLOAK_ISSUER?.trim();
  const raw = internal || publicIssuer;
  return raw ? raw.replace(/\/$/, "") : undefined;
}

/**
 * Sign-in is on when Keycloak and the session secret are set, unless explicitly disabled.
 * Fails closed at production runtime when OIDC is enabled (or not explicitly disabled) and
 * required configuration is missing (SEC-11).
 */
export function isOidcEnabled(): boolean {
  const explicit = process.env.REPODY_OIDC_ENABLED?.trim().toLowerCase();
  if (explicit === "false") return false;

  const configured = Boolean(
    keycloakIssuer() &&
    process.env.AUTH_KEYCLOAK_ID?.trim() &&
    process.env.BETTER_AUTH_SECRET?.trim(),
  );
  if (configured) return true;

  const isBuildPhase = process.env.NEXT_PHASE === "phase-production-build";
  const mustFailClosed =
    explicit === "true" || (process.env.NODE_ENV === "production" && !isBuildPhase);
  if (mustFailClosed) {
    throw new Error(
      "OIDC configuration is incomplete: set AUTH_KEYCLOAK_ISSUER (or AUTH_KEYCLOAK_INTERNAL_ISSUER), AUTH_KEYCLOAK_ID, and BETTER_AUTH_SECRET, or explicitly set REPODY_OIDC_ENABLED=false for local non-OIDC runs.",
    );
  }
  return false;
}
