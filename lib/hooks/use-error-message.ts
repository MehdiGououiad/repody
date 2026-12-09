import { useTranslations } from "next-intl";
import { ApiError } from "@/lib/api/api-error";

/**
 * Turn a failed action into a sentence for the user. A 403 gets a translated explanation instead
 * of Core's "Missing permission …" detail; other errors keep their message, else `fallback`.
 */
export function useErrorMessage(): (error: unknown, fallback: string) => string {
  const t = useTranslations("common");
  return (error, fallback) => {
    if (error instanceof ApiError && error.status === 403) return t("forbidden");
    return error instanceof Error && error.message ? error.message : fallback;
  };
}
