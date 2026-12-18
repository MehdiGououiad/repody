"use client";

import { clearSessionSlots } from "@/lib/hooks/use-session-storage";

/**
 * End the session via CSRF-protected POST and go to the login page. Clears tab-scoped
 * sessionStorage before navigating so a subsequent user on the same browser never sees
 * prior-user state (`WEB-05`). With `returnTo` (the API refused the token), only the app's
 * cookies are cleared and sign-in returns there; without it, the Keycloak session ends too.
 */
export function signOutToLogin(returnTo?: string): void {
  clearSessionSlots();
  const logout = new URL("/logout", window.location.origin);
  if (returnTo) logout.searchParams.set("callbackUrl", returnTo);
  else logout.searchParams.set("sso", "1");

  const form = document.createElement("form");
  form.method = "POST";
  form.action = logout.toString();
  form.style.display = "none";
  document.body.appendChild(form);
  form.submit();
}

let signingOut = false;

/** Sign out once and return to the sign-in page (Core answered 401). */
export function handleUnauthorized(): void {
  if (typeof window === "undefined") return;
  if (signingOut || window.location.pathname.startsWith("/login")) return;
  signingOut = true;
  signOutToLogin(window.location.pathname + window.location.search);
}
