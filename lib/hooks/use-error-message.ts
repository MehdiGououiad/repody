"use client";

import { useTranslations } from "next-intl";
import { ApiError, apiErrorMessage } from "@/lib/api/api-error";

/**
 * Turn a failed action into a sentence in the user's language: the text of Core's error code, or
 * of the HTTP status when it says enough. Any other error keeps its message, else `fallback`.
 */
export function useErrorMessage(): (error: unknown, fallback: string) => string {
  const t = useTranslations("errors");
  const tCommon = useTranslations("common");
  return (error, fallback) => {
    if (!(error instanceof ApiError)) {
      return (error instanceof Error ? error.message : apiErrorMessage(error)) || fallback;
    }
    if (error.code && t.has(error.code)) return t(error.code, error.params ?? {});
    if (error.status === 403) return tCommon("forbidden");
    if (error.status === 404) return t("http_404");
    if (error.status === 429) return t("http_429");
    if (error.status >= 500) return t("unavailable");
    return error.message || fallback;
  };
}
