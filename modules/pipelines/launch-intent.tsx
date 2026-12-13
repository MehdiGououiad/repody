"use client";

import { useTranslations } from "next-intl";
import { useState } from "react";
import { Button } from "@/components/ui/button";
import { createCaseWithFiles } from "./api";
import type { CreateCaseRequest, LaunchPipelineRequest } from "@/lib/api/generated/core/model";
import { launchPipeline } from "@/lib/api/generated/core/pipelines/pipelines";

export function useLaunchIntent(draftId?: string) {
  const slot = draftId ? `repody.pendingDraft:${draftId}` : "repody.pendingPipelineLaunch";
  const [pendingKey, setPendingKey] = useState<string | null>(null);

  function clear() {
    sessionStorage.removeItem(slot);
    setPendingKey(null);
  }

  const pendingStandalone = pendingKey?.startsWith("case:");

  async function withKey<T>(standalone: boolean, send: (key: string) => Promise<T>) {
    // After a reload, ask before replaying. Only the opaque key survives in this tab.
    const saved = sessionStorage.getItem(slot);
    if (saved && saved !== pendingKey) {
      setPendingKey(saved);
      return null;
    }
    if (pendingKey && pendingStandalone !== standalone) return null;
    const key = saved ?? `${standalone ? "case:" : ""}${crypto.randomUUID()}`;
    sessionStorage.setItem(slot, key);
    setPendingKey(key);
    const result = await send(key);
    clear();
    return result;
  }

  function submit(request: LaunchPipelineRequest, files: File[]) {
    return withKey(false, (key) =>
      launchPipeline(
        { launch: JSON.stringify(request), files },
        { headers: { "Idempotency-Key": key } },
      ),
    );
  }

  function submitCase(request: CreateCaseRequest, files: File[]) {
    return withKey(true, (key) => createCaseWithFiles(request, files, key));
  }

  return { pending: Boolean(pendingKey), pendingStandalone, submit, submitCase, clear };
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
