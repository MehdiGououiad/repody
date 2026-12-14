"use client";

import { useSyncExternalStore } from "react";

const listeners = new Set<() => void>();

function notify() {
  for (const listener of listeners) listener();
}

function subscribe(listener: () => void) {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

/** Read a tab-scoped value from sessionStorage (null during SSR). */
export function readSessionSlot(slot: string): string | null {
  if (typeof window === "undefined") return null;
  return sessionStorage.getItem(slot);
}

/** Persist or clear a tab-scoped value in sessionStorage and notify subscribers. */
export function writeSessionSlot(slot: string, value: string | null): void {
  if (typeof window === "undefined") return;
  if (value) {
    sessionStorage.setItem(slot, value);
  } else {
    sessionStorage.removeItem(slot);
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
