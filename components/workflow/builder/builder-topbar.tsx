"use client";

import { useShortcut, useShortcutHint } from "@ui-sdk/react/shortcuts";
import { Check, CircleAlert, Dot } from "lucide-react";
import { AnimatePresence, motion } from "motion/react";
import { useTranslations } from "next-intl";
import { useCan } from "@/components/auth/access-context";
import { AppLink } from "@/components/ui/app-link";
import { Button } from "@/components/ui/button";
import { BareInput, inlineFieldClass } from "@/components/ui/input";
import { Tooltip } from "@/components/ui/tooltip";
import type { BuilderSync, SaveState } from "@/components/workflow/builder/use-builder-workflow";
import { cn } from "@/lib/utils";

export function BuilderTopbar({
  name,
  deployed,
  publishedVersion,
  sync,
  saveState,
  steps,
  onNameChange,
  onSaveDraft,
}: {
  name: string;
  deployed: boolean;
  publishedVersion: number | null;
  sync: BuilderSync;
  saveState: SaveState;
  steps?: React.ReactNode;
  onNameChange: (name: string) => void;
  onSaveDraft: () => void;
}) {
  const t = useTranslations("workflows.builder");
  const tCommon = useTranslations("common");
  const saveHint = useShortcutHint("mod+s");
  const canEdit = useCan("case:write");
  useShortcut("mod+s", onSaveDraft, { allowInInput: true, description: tCommon("saveDraft") });

  return (
    <>
      <header className="sticky top-0 z-20 flex h-11 shrink-0 items-center gap-2 border-b border-line bg-panel/90 px-3 backdrop-blur-md md:px-4">
        <AppLink
          href="/workflows"
          className="hidden shrink-0 text-[13px] font-medium text-ink-3 transition-colors duration-100 hover:text-ink sm:block"
        >
          {t("backToWorkflows")}
        </AppLink>
        <span className="hidden text-ink-4 sm:block" aria-hidden>
          /
        </span>
        <h1 className="sr-only">{name.trim() || t("namePlaceholder")}</h1>
        <BareInput
          value={name}
          onChange={(e) => onNameChange(e.target.value)}
          readOnly={!canEdit}
          placeholder={t("namePlaceholder")}
          aria-label={t("nameLabel")}
          // oxlint-disable-next-line jsx-a11y/no-autofocus -- a new workflow (no name yet) starts with its name field.
          autoFocus={!name}
          className={cn(
            inlineFieldClass,
            "h-7 w-auto min-w-24 max-w-64 font-semibold [field-sizing:content]",
          )}
        />
        <span
          className={cn(
            "hidden h-5 shrink-0 items-center gap-1.5 rounded-full px-2 text-xs font-medium sm:inline-flex",
            deployed ? "bg-pass-wash text-pass-ink" : "bg-selected text-ink-3",
          )}
        >
          <span
            className={cn("size-1.5 rounded-full", deployed ? "bg-pass" : "bg-ink-4")}
            aria-hidden
          />
          {publishedVersion !== null
            ? t("core.published", { version: publishedVersion })
            : t("statusDraft")}
        </span>

        {steps ? (
          <div className="mx-auto overflow-x-auto">{steps}</div>
        ) : (
          <span className="flex-1" />
        )}

        <div className="flex shrink-0 items-center gap-2">
          <AnimatePresence mode="wait" initial={false}>
            <motion.span
              key={saveState.kind}
              initial={{ opacity: 0, y: 3 }}
              animate={{ opacity: 1, y: 0 }}
              exit={{ opacity: 0, y: -3 }}
              transition={{ duration: 0.15 }}
              className={cn(
                "hidden items-center gap-1 text-xs lg:flex",
                saveState.kind === "failed" ? "text-warn-ink" : "text-ink-4",
              )}
              aria-live="polite"
            >
              {saveState.kind === "saving" ? (
                tCommon("saving")
              ) : saveState.kind === "deploying" ? (
                tCommon("deploying")
              ) : saveState.kind === "failed" ? (
                <>
                  <CircleAlert className="size-3" aria-hidden />
                  {t("notSaved")}
                </>
              ) : saveState.kind === "viewOnly" ? (
                <span title={t("viewOnlyHint")}>{t("viewOnly")}</span>
              ) : saveState.kind === "unsaved" ? (
                <>
                  <Dot className="size-3" aria-hidden />
                  {t("unsaved")}
                </>
              ) : (
                <>
                  <Check className="size-3" aria-hidden />
                  {t("saved")}
                </>
              )}
            </motion.span>
          </AnimatePresence>
          {canEdit ? (
            <Tooltip label={tCommon("saveDraft")} shortcut={saveHint.text}>
              <Button variant="ghost" disabled={sync !== "idle"} onClick={onSaveDraft}>
                {tCommon("saveDraft")}
              </Button>
            </Tooltip>
          ) : null}
        </div>
      </header>
      {saveState.kind === "failed" ? (
        <output className="flex shrink-0 items-center gap-2 border-b border-warn/40 bg-warn-wash px-4 py-2 text-xs text-warn-ink">
          <CircleAlert className="size-3.5 shrink-0" aria-hidden />
          <span>{saveState.reason}</span>
          {saveState.stale ? (
            <Button
              variant="secondary"
              size="xs"
              className="ms-auto"
              onClick={() => window.location.reload()}
            >
              {t("reloadDraft")}
            </Button>
          ) : null}
        </output>
      ) : null}
    </>
  );
}
