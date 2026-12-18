"use client";

import { readSessionSlot, useSessionSlot, writeSessionSlot } from "./use-session-storage";

/** Show an unresolved submission before the first click, including after reload. */
export function useSubmissionIntent(slot: string) {
  const pendingKey = useSessionSlot(slot);

  function claim(prefix = "") {
    const saved = readSessionSlot(slot);
    if (saved !== pendingKey) return null;
    const key = saved ?? `${prefix}${crypto.randomUUID()}`;
    writeSessionSlot(slot, key);
    return key;
  }

  function clear() {
    writeSessionSlot(slot, null);
  }

  return { pendingKey, claim, clear };
}
