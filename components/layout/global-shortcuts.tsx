"use client";

import { createDialogController } from "@ui-sdk/react/dialog";
import { shortcuts, useShortcut } from "@ui-sdk/react/shortcuts";
import { usePathname, useRouter } from "next/navigation";
import { useTranslations } from "next-intl";
import { useRef, useState } from "react";
import { useCanCreateWorkflow } from "@/components/auth/access-context";
import {
  Dialog,
  DialogBackdrop,
  DialogBody,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Kbd } from "@/components/ui/kbd";
import {
  useEntitlements,
  useHasCore,
  useHasModule,
  useShowModuleSwitcher,
} from "@/modules/core/entitlement-context";
import { hasLegacyIdp } from "@/modules/core/entitlements";
import { resolveActiveWorkspace } from "@/modules/core/manifests";
import { CommandPalette, openCommandPalette } from "./command-palette";

const help = createDialogController();
const SEQUENCE_MS = 1200;
const GO_KEYS = {
  o: "/dashboard",
  c: "/operations",
  w: "/workflows",
  r: "/audits",
  h: "/hub",
  f: "/fraud",
  p: "/cases",
  s: "/settings",
} as const;
const GO_LABELS = {
  o: "dashboard",
  c: "operations",
  w: "workflows",
  r: "audits",
  h: "hub",
  f: "fraud",
  p: "cases",
  s: "settings",
} as const;

/** Shortcuts that work on every page: search, create, go to (G then a letter), help (?). */
export function GlobalShortcuts() {
  const router = useRouter();
  const pathname = usePathname();
  const t = useTranslations("shell");
  const tNav = useTranslations("nav");
  const goPending = useRef(0);
  const entitlements = useEntitlements();
  const hasIdp = useHasModule("idp");
  const legacyIdp = hasLegacyIdp(entitlements);
  const hasFraud = useHasModule("fraud");
  const hasCore = useHasCore();
  const showSwitcher = useShowModuleSwitcher();
  const canCreateWorkflow = useCanCreateWorkflow();
  const activeWorkspace = resolveActiveWorkspace(pathname, entitlements);
  const [listed, setListed] = useState<ReturnType<typeof shortcuts.list>>([]);

  const createAction =
    activeWorkspace === "fraud" && hasFraud
      ? { href: "/fraud?new=1", label: tNav("newScan") }
      : (activeWorkspace === "cases" || activeWorkspace === "hub") && hasCore
        ? { href: "/cases?new=1", label: tNav("newPipeline") }
        : hasIdp && canCreateWorkflow
          ? { href: "/workflows/new", label: tNav("newWorkflow") }
          : null;

  const availableGoLetters = [
    ...(showSwitcher ? ["H"] : []),
    ...(legacyIdp ? ["O", "C", "R"] : []),
    ...(hasIdp ? ["W"] : []),
    ...(hasFraud ? ["F"] : []),
    ...(hasCore ? ["P"] : []),
    "S",
  ];

  useShortcut("mod+k", openCommandPalette, { description: t("search") });
  useShortcut("/", openCommandPalette, { description: t("search") });
  // C creates for the active workspace, unless it ends a G sequence (G then C opens control room).
  useShortcut(
    "c",
    () => {
      if (createAction) router.push(createAction.href);
    },
    {
      when: () => Boolean(createAction) && Date.now() - goPending.current >= SEQUENCE_MS,
      description: createAction?.label ?? tNav("newWorkflow"),
    },
  );
  useShortcut(
    "g",
    () => {
      goPending.current = Date.now();
    },
    { description: `G ${t("then")} ${availableGoLetters.join(", ")}` },
  );

  const go = (key: keyof typeof GO_KEYS, enabled: boolean) => ({
    run: () => {
      goPending.current = 0;
      router.push(GO_KEYS[key]);
    },
    options: {
      when: () => enabled && Date.now() - goPending.current < SEQUENCE_MS,
      description: t("goTo", { page: tNav(GO_LABELS[key]) }),
    },
  });

  const o = go("o", legacyIdp);
  const c = go("c", legacyIdp);
  const w = go("w", hasIdp);
  const r = go("r", legacyIdp);
  const h = go("h", showSwitcher);
  const f = go("f", hasFraud);
  const p = go("p", hasCore);
  const s = go("s", true);

  useShortcut("o", o.run, o.options);
  useShortcut("c", c.run, c.options);
  useShortcut("w", w.run, w.options);
  useShortcut("r", r.run, r.options);
  useShortcut("h", h.run, h.options);
  useShortcut("f", f.run, f.options);
  useShortcut("p", p.run, p.options);
  useShortcut("s", s.run, s.options);

  useShortcut(
    "shift+?",
    () => {
      setListed(shortcuts.list());
      void help.open();
    },
    { description: t("shortcuts") },
  );

  return (
    <>
      <CommandPalette />
      <Dialog controller={help}>
        <DialogBackdrop />
        <DialogContent size="sm">
          <DialogHeader>
            <DialogTitle>{t("shortcuts")}</DialogTitle>
            <DialogDescription>{t("shortcutsHint")}</DialogDescription>
          </DialogHeader>
          <DialogBody>
            {listed.length ? (
              <ul className="flex flex-col">
                {Array.from(
                  Map.groupBy(listed, (entry) => entry.description ?? ""),
                  ([description, entries]) => (
                    <li
                      key={description}
                      className="flex h-8 items-center justify-between gap-4 border-t border-line text-[13px] first:border-t-0"
                    >
                      <span className="text-ink-2 first-letter:uppercase">{description}</span>
                      <span className="flex gap-1">
                        {entries.map((entry) => (
                          <Kbd key={entry.keys}>{entry.hint}</Kbd>
                        ))}
                      </span>
                    </li>
                  ),
                )}
              </ul>
            ) : (
              <p className="text-[13px] text-ink-3">{t("noShortcuts")}</p>
            )}
          </DialogBody>
        </DialogContent>
      </Dialog>
    </>
  );
}
