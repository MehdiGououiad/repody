"use client";

import * as Sentry from "@sentry/nextjs";
import { useEffect } from "react";
import { useHydrated } from "@/lib/hooks/use-hydrated";

const MESSAGES = {
  en: {
    title: "Something went wrong",
    reported: "The error has been recorded.",
    retry: "Try again",
  },
  fr: {
    title: "Une erreur est survenue",
    reported: "L'erreur a été enregistrée.",
    retry: "Réessayer",
  },
} as const;

/** Replaces the root layout when it fails: no translation provider and no brand stylesheet
 * here, so the 3 fallback strings are inlined (avoiding bundling 100 KB of full message JSON). */
export default function GlobalError({
  error,
  reset,
}: {
  error: Error & { digest?: string };
  reset: () => void;
}) {
  useEffect(() => {
    Sentry.captureException(error);
  }, [error]);
  const french = useHydrated() && navigator.language.toLowerCase().startsWith("fr");
  const t = french ? MESSAGES.fr : MESSAGES.en;

  return (
    <html lang={french ? "fr" : "en"} style={{ colorScheme: "light dark" }}>
      <body
        style={{
          margin: 0,
          minHeight: "100dvh",
          display: "grid",
          placeItems: "center",
          font: "14px/1.5 ui-sans-serif, system-ui, sans-serif",
          background: "Canvas",
          color: "CanvasText",
        }}
      >
        <div style={{ maxWidth: 360, padding: 24 }}>
          <h1 style={{ fontSize: 18, fontWeight: 600, margin: "0 0 6px" }}>{t.title}</h1>
          <p style={{ margin: "0 0 16px", opacity: 0.7 }}>{t.reported}</p>
          <button
            type="button"
            onClick={() => reset()}
            style={{ font: "inherit", fontWeight: 500, padding: "6px 12px", cursor: "pointer" }}
          >
            {t.retry}
          </button>
        </div>
      </body>
    </html>
  );
}
