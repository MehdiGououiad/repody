import { type ClassValue, clsx } from "clsx";
import { twMerge } from "tailwind-merge";

export function cn(...inputs: ClassValue[]): string {
  return twMerge(clsx(inputs));
}

/** Byte size with Intl unit formatting, e.g. "0.5 kB", "300 kB", "25 MB". */
export function formatBytes(bytes: number, locale: string): string {
  const [value, unit] =
    bytes < 1024 ** 2 ? [bytes / 1024, "kilobyte"] : [bytes / 1024 ** 2, "megabyte"];
  return new Intl.NumberFormat(locale, {
    style: "unit",
    unit,
    maximumFractionDigits: unit === "megabyte" || bytes < 10 * 1024 ? 1 : 0,
  }).format(value);
}

export function shortId(): string {
  return crypto.randomUUID().slice(0, 8);
}

/** An extracted value for display: numbers in the reader's locale, tables and lists as JSON. */
export function formatExtractedFieldValue(value: unknown, locale: string): string {
  if (value === null || value === undefined) return "—";
  if (typeof value === "number") return new Intl.NumberFormat(locale).format(value);
  if (typeof value === "string") return value;
  return JSON.stringify(value);
}

type StateClass<S> = string | ((state: S) => string | undefined) | undefined;

/** Our classes first, then the caller's: ui-sdk parts accept a class name or a function of state. */
export function partClass<S>(base: string, className: StateClass<S>): StateClass<S> {
  return typeof className === "function"
    ? (state: S) => cn(base, className(state))
    : cn(base, className);
}
