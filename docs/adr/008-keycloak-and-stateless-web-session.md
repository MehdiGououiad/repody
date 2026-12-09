---
status: accepted
date: 2026-12-09
---

# 008 Keycloak is the identity provider; the web app keeps sessions in cookies only

## Context and problem statement

Clients install Repody on premise and often bring their own directory (LDAP, Active Directory,
SAML). Roles and tenants must come from one place. The web app should scale to several replicas
without a session store.

## Considered options

1. Users and passwords in Core.
2. Keycloak (OIDC) as the identity provider, with a session database in the web app.
3. Keycloak, with the web app's session held only in encrypted, HTTP-only cookies.

## Decision outcome

Chosen option: 3.

- Keycloak 26 holds users, the realm roles (`viewer`, `operator`, `checker`, `admin`,
  `platform_admin`) and the tenant groups (`client-*`). Core maps roles to its permissions
  (`repody_core.domain.identity`) and administers Keycloak through its admin API.
- The web app (Next.js, Better Auth) stores the session in encrypted, HTTP-only cookies; it has no
  database. `proxy.ts` checks the session synchronously, without network I/O.
- Token refresh is safe across replicas: Keycloak revokes a used refresh token but accepts a short
  reuse (`refreshTokenMaxReuse`: 2 in production, 10 in the development realm).
- Calls to Core go through the web app's proxy route, which checks the request's origin. Redirects
  are built from the configured public origin (`BETTER_AUTH_URL`).

### Consequences

- Good: clients federate their own directory in Keycloak; the web app is stateless.
- Bad: Keycloak is one more service to run and upgrade.
- Bad: when a session ends, the user signs in again and an open form is lost (UX finding,
  2026-12-09).

### Confirmation

`lib/auth/auth.test.ts` covers the redirect origin; the UX tests on staging end a session mid-form
(`benchmarks/staging/ux`, [A6](../ARCHITECTURE-PRINCIPLES.md)).
