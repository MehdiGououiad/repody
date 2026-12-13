"use client";

import { useTranslations } from "next-intl";
import { useState } from "react";
import { Button } from "@/components/ui/button";
import type { LaunchPipelineRequest } from "@/lib/api/generated/core/model";
import { launchPipeline } from "@/lib/api/generated/core/pipelines/pipelines";

export function useLaunchIntent(draftId?: string) {
  const slot = draftId ? `repody.pendingDraft:${draftId}` : "repody.pendingPipelineLaunch";
  const [pendingKey, setPendingKey] = useState<string | null>(null);

  function clear() {
    sessionStorage.removeItem(slot);
    setPendingKey(null);
  }

  function needsConfirmation() {
    // After a reload, ask before replaying. Only the opaque key survives in this tab.
    const saved = sessionStorage.getItem(slot);
    if (saved && saved !== pendingKey) {
      setPendingKey(saved);
      return true;
    }
    return false;
  }

  async function submit(request: LaunchPipelineRequest, files: File[]) {
    if (needsConfirmation()) return null;
    const key = pendingKey ?? crypto.randomUUID();
    sessionStorage.setItem(slot, key);
    setPendingKey(key);
    const run = await launchPipeline(
      { launch: JSON.stringify(request), files },
      { headers: { "Idempotency-Key": key } },
    );
    clear();
    return run;
  }

  return { pending: Boolean(pendingKey), needsConfirmation, submit, clear };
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
