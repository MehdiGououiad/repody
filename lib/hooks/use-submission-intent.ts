"use client";

import { useState } from "react";

/** Keep only the opaque key. After reload, require confirmation before replaying a submission. */
export function useSubmissionIntent(slot: string) {
  const [pendingKey, setPendingKey] = useState<string | null>(null);

  function claim(prefix = "") {
    const saved = sessionStorage.getItem(slot);
    if (saved && saved !== pendingKey) {
      setPendingKey(saved);
      return null;
    }
    const key = saved ?? `${prefix}${crypto.randomUUID()}`;
    sessionStorage.setItem(slot, key);
    setPendingKey(key);
    return key;
  }

  function clear() {
    sessionStorage.removeItem(slot);
    setPendingKey(null);
  }

  return { pendingKey, claim, clear };
}
