"use client";

/** End the session and go to the login page (back to `returnTo` after signing in again). */
export async function signOutToLogin(returnTo?: string): Promise<void> {
  await fetch("/api/auth/sign-out", {
    method: "POST",
    credentials: "same-origin",
  }).catch(() => undefined);
  const login = new URL("/login", window.location.origin);
  if (returnTo) login.searchParams.set("callbackUrl", returnTo);
  window.location.assign(login);
}
