"use client";

import { useTimeZone } from "next-intl";
import { useEffect, useRef } from "react";
import { setTimeZone } from "@/app/actions/preferences";

/** Tells the server the browser's time zone once per session when it differs from the cookie. */
export function TimeZoneSync() {
  const serverZone = useTimeZone();
  const syncedRef = useRef(false);
  useEffect(() => {
    if (syncedRef.current) return;
    const zone = Intl.DateTimeFormat().resolvedOptions().timeZone;
    if (zone && zone !== serverZone) {
      syncedRef.current = true;
      void setTimeZone(zone);
    }
  }, [serverZone]);
  return null;
}
