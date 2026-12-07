"use server";

import { revalidatePath } from "next/cache";
import { cookies } from "next/headers";
import { isLocale, LOCALE_COOKIE, type Locale, TIME_ZONE_COOKIE } from "@/i18n/config";

const ONE_YEAR = 60 * 60 * 24 * 365;

async function remember(name: string, value: string, { revalidate }: { revalidate: boolean }) {
  const store = await cookies();
  store.set(name, value, {
    path: "/",
    maxAge: ONE_YEAR,
    sameSite: "lax",
    secure: process.env.NODE_ENV === "production",
  });
  if (revalidate) {
    // Re-render every server component with the new preference.
    revalidatePath("/", "layout");
  }
}

export async function setLocale(locale: Locale) {
  if (!isLocale(locale)) throw new Error(`Unsupported locale: ${locale}`);
  await remember(LOCALE_COOKIE, locale, { revalidate: true });
}

/** The browser's time zone, so future server renders format dates in the reader's clock without
 * forcing an immediate double SSR re-render on first load. */
export async function setTimeZone(zone: string) {
  try {
    new Intl.DateTimeFormat("en", { timeZone: zone });
  } catch {
    throw new Error(`Unknown time zone: ${zone}`);
  }
  await remember(TIME_ZONE_COOKIE, zone, { revalidate: false });
}
