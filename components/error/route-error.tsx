"use client";

import Link from "next/link";
import { useTranslations } from "next-intl";
import { useEffect } from "react";
import { Button } from "@/components/ui/button";
import { StatusGlyph } from "@/components/ui/status-glyph";
import { reportClientError } from "@/lib/report-error";

/** A page that failed to load: what happened, and the two ways on. */
export default function RouteError({
  error,
  retry,
}: {
  error: Error & { digest?: string };
  retry: () => void;
}) {
  const t = useTranslations("error");
  useEffect(() => {
    reportClientError(error, error.digest ? { digest: error.digest } : undefined);
  }, [error]);
  return (
    <div className="mx-auto flex max-w-md flex-col gap-4 px-6 py-20">
      <StatusGlyph status="failed" className="size-5" />
      <div>
        <h2 className="text-base font-semibold text-ink">{t("title")}</h2>
        <p className="mt-1 text-sm text-ink-3">{t("section")}</p>
      </div>
      <div className="flex gap-2">
        <Button size="sm" onClick={() => retry()}>
          {t("retry")}
        </Button>
        <Button size="sm" variant="ghost" render={<Link href="/" />}>
          {t("home")}
        </Button>
      </div>
    </div>
  );
}
