"use client";

import { useFormatter, useNow } from "next-intl";

const SEVEN_DAYS_MS = 7 * 24 * 3600 * 1000;

/** Compact relative timestamp that switches to a short calendar date after 7 days. */
export function RelativeTime({ value }: { value: string }) {
  const format = useFormatter();
  const now = useNow({ updateInterval: 60_000 });
  const date = new Date(value);
  const recent = now.getTime() - date.getTime() < SEVEN_DAYS_MS;
  return (
    <time
      dateTime={date.toISOString()}
      title={format.dateTime(date, { dateStyle: "full", timeStyle: "short" })}
      suppressHydrationWarning
    >
      {recent
        ? format.relativeTime(date, now)
        : format.dateTime(date, { day: "numeric", month: "short" })}
    </time>
  );
}
