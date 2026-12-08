/** Shared Keycloak OIDC runtime configuration helpers (safe in Proxy and Node runtimes). */

export function keycloakIssuer(): string | undefined {
  const internal = process.env.AUTH_KEYCLOAK_INTERNAL_ISSUER?.trim();
  const publicIssuer = process.env.AUTH_KEYCLOAK_ISSUER?.trim();
  const raw = internal || publicIssuer;
  return raw ? raw.replace(/\/$/, "") : undefined;
}

/** Sign-in is on when Keycloak and the session secret are set, unless explicitly disabled. */
export function isOidcEnabled(): boolean {
  return Boolean(
    process.env.REPODY_OIDC_ENABLED !== "false" &&
    keycloakIssuer() &&
    process.env.AUTH_KEYCLOAK_ID?.trim() &&
    process.env.BETTER_AUTH_SECRET?.trim(),
  );
}
