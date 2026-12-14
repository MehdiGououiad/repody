"use client";

import { useState } from "react";
import { readSessionSlot, writeSessionSlot } from "./use-session-storage";

/** Keep only the opaque key. After reload, require confirmation before replaying a submission. */
export function useSubmissionIntent(slot: string) {
  const [state, setState] = useState<{ slot: string; key: string | null }>({ slot, key: null });
  const pendingKey = state.slot === slot ? state.key : null;

  function claim(prefix = "") {
    const saved = readSessionSlot(slot);
    if (saved && saved !== pendingKey) {
      setState({ slot, key: saved });
      return null;
    }
    const key = saved ?? `${prefix}${crypto.randomUUID()}`;
    writeSessionSlot(slot, key);
    setState({ slot, key });
    return key;
  }

  function clear() {
    writeSessionSlot(slot, null);
    setState({ slot, key: null });
  }

  return { pendingKey, claim, clear };
}
