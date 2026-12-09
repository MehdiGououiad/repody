"use client";

/**
 * End the session and go to the login page. With `returnTo` (the API refused the token), only the
 * app's cookies are cleared and sign-in returns there; without it (the user signed out), the
 * Keycloak session ends too.
 */
export function signOutToLogin(returnTo?: string): void {
  const logout = new URL("/logout", window.location.origin);
  if (returnTo) logout.searchParams.set("callbackUrl", returnTo);
  else logout.searchParams.set("sso", "1");
  window.location.assign(logout);
}

let signingOut = false;

/** Sign out once and return to the sign-in page (Core answered 401). */
export function handleUnauthorized(): void {
  if (typeof window === "undefined") return;
  if (signingOut || window.location.pathname.startsWith("/login")) return;
  signingOut = true;
  signOutToLogin(window.location.pathname + window.location.search);
}
