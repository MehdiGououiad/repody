"use client";

import { useSyncExternalStore } from "react";

const listeners = new Set<() => void>();
// Keep retries stable in this tab when writes are blocked or storage is full.
const fallback = new Map<string, string | null>();
let activeScope: string | null = null;

function notify() {
  for (const listener of listeners) listener();
}

function subscribe(listener: () => void) {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

function scopedKey(slot: string): string {
  return activeScope ? `${activeScope}:${slot}` : slot;
}

/** Namespace tab-scoped sessionStorage slots by the active user's subject (`WEB-05`). */
export function setSessionScope(subject: string | null): void {
  const next = subject?.trim() || null;
  if (activeScope === next) return;
  activeScope = next;
  notify();
}

/** Wipe tab-scoped sessionStorage on sign-out so the next user on this browser starts clean. */
export function clearSessionSlots(): void {
  if (typeof window === "undefined") return;
  fallback.clear();
  try {
    sessionStorage.clear();
  } catch {
    // Blocked browser storage degrades cleanly without blocking sign-out.
  }
  notify();
}

/** Read a tab-scoped value from sessionStorage. */
export function readSessionSlot(slot: string): string | null {
  if (typeof window === "undefined") return null;
  const key = scopedKey(slot);
  if (fallback.has(key)) return fallback.get(key) ?? null;
  try {
    return sessionStorage.getItem(key);
  } catch {
    return null;
  }
}

/** Persist or clear a tab-scoped value in sessionStorage and notify subscribers. */
export function writeSessionSlot(slot: string, value: string | null): void {
  if (typeof window === "undefined") return;
  const key = scopedKey(slot);
  try {
    if (value) {
      sessionStorage.setItem(key, value);
    } else {
      sessionStorage.removeItem(key);
    }
    fallback.delete(key);
  } catch {
    fallback.set(key, value);
  }
  notify();
}

/** Subscribe to a single tab-scoped sessionStorage slot without hydration mismatch. */
export function useSessionSlot(
  slot: string,
  parse: (raw: string | null) => string | null = (raw) => raw,
): string | null {
  return useSyncExternalStore(
    subscribe,
    () => parse(readSessionSlot(slot)),
    () => null,
  );
}
