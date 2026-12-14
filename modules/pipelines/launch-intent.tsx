"use client";

import Link from "next/link";
import { useTranslations } from "next-intl";
import { useSyncExternalStore } from "react";
import { useSubmissionIntent } from "@/lib/hooks/use-submission-intent";
import { Button } from "@/components/ui/button";
import { createCaseWithFiles } from "./api";
import type { CreateCaseRequest, LaunchPipelineRequest } from "@/lib/api/generated/core/model";
import { launchPipeline } from "@/lib/api/generated/core/pipelines/pipelines";

const ACCEPTED_CASE_PATH = /^\/cases\/[A-Za-z0-9_-]+(?:\?pipelineId=[A-Za-z0-9_-]+)?$/;
const acceptedListeners = new Set<() => void>();

function notifyAccepted() {
  for (const listener of acceptedListeners) listener();
}

function subscribeAccepted(listener: () => void) {
  acceptedListeners.add(listener);
  return () => {
    acceptedListeners.delete(listener);
  };
}

export function parseAcceptedLaunchPath(value: string | null): string | null {
  if (!value) return null;
  return ACCEPTED_CASE_PATH.test(value) ? value : null;
}

export function readAcceptedLaunchPath(slot: string): string | null {
  if (typeof window === "undefined") return null;
  return parseAcceptedLaunchPath(sessionStorage.getItem(slot));
}

export function writeAcceptedLaunchPath(slot: string, path: string | null): void {
  if (typeof window === "undefined") return;
  const safe = parseAcceptedLaunchPath(path);
  if (safe) {
    sessionStorage.setItem(slot, safe);
  } else {
    sessionStorage.removeItem(slot);
  }
  notifyAccepted();
}

export function useLaunchIntent(draftId?: string) {
  const slot = draftId ? `repody.pendingDraft:${draftId}` : "repody.pendingPipelineLaunch";
  const acceptedSlot = draftId
    ? `repody.acceptedDraft:${draftId}`
    : "repody.acceptedPipelineLaunch";
  const { pendingKey, claim, clear } = useSubmissionIntent(slot);
  const acceptedPath = useSyncExternalStore(
    subscribeAccepted,
    () => readAcceptedLaunchPath(acceptedSlot),
    () => null,
  );
  const pendingStandalone = pendingKey?.startsWith("case:");

  async function withKey<T>(
    standalone: boolean,
    send: (key: string) => Promise<T>,
    toPath: (result: T) => string,
  ) {
    if (pendingKey && pendingStandalone !== standalone) return null;
    const key = claim(standalone ? "case:" : "");
    if (!key) return null;
    const result = await send(key);
    writeAcceptedLaunchPath(acceptedSlot, toPath(result));
    clear();
    return result;
  }

  function submit(request: LaunchPipelineRequest, files: File[]) {
    return withKey(
      false,
      (key) =>
        launchPipeline(
          { launch: JSON.stringify(request), files },
          { headers: { "Idempotency-Key": key } },
        ),
      (run) => `/cases/${encodeURIComponent(run.case_id)}?pipelineId=${encodeURIComponent(run.id)}`,
    );
  }

  function submitCase(request: CreateCaseRequest, files: File[]) {
    return withKey(
      true,
      (key) => createCaseWithFiles(request, files, key),
      (created) => `/cases/${encodeURIComponent(created.id)}`,
    );
  }

  function clearAccepted() {
    writeAcceptedLaunchPath(acceptedSlot, null);
  }

  return {
    pending: Boolean(pendingKey),
    pendingStandalone,
    acceptedPath,
    submit,
    submitCase,
    clear,
    clearAccepted,
  };
}

export function LaunchRecovery({ onSeparate }: Readonly<{ onSeparate: () => void }>) {
  const t = useTranslations("cases");
  return (
    <div className="flex flex-col items-start gap-2 text-sm">
      <output>{t("pendingLaunch")}</output>
      <Button type="button" variant="secondary" size="sm" onClick={onSeparate}>
        {t("separateLaunch")}
      </Button>
    </div>
  );
}

export function AcceptedLaunchNotice({
  href,
  onDismiss,
}: Readonly<{ href: string; onDismiss: () => void }>) {
  const t = useTranslations("cases");
  return (
    <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-line bg-raised px-3 py-2 text-xs">
      <output className="text-ink-2">{t("acceptedLaunch")}</output>
      <div className="flex items-center gap-1.5">
        <Button variant="secondary" size="xs" render={<Link href={href} />}>
          {t("openExistingRun")}
        </Button>
        <Button type="button" variant="ghost" size="xs" onClick={onDismiss}>
          {t("dismissExistingRun")}
        </Button>
      </div>
    </div>
  );
}
