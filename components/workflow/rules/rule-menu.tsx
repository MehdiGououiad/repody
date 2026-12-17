"use client";

import { MoreHorizontal, Trash2 } from "lucide-react";
import { useTranslations } from "next-intl";
import { Button } from "@/components/ui/button";
import { Menu, MenuContent, MenuItem, MenuTrigger } from "@/components/ui/menu";
import { confirmAction } from "@/components/ui/overlays";

export function RuleMenu({ name, onRemove }: { name: string; onRemove: () => void }) {
  const t = useTranslations("workflows.builder.rules");
  const tCommon = useTranslations("common");
  return (
    <Menu
      onAction={async () => {
        const yes = await confirmAction({
          title: t("removeTitle", { name: name || t("newLogicName") }),
          description: tCommon("deleteWarning"),
          confirmLabel: tCommon("remove"),
          cancelLabel: tCommon("cancel"),
          danger: true,
        });
        if (yes) onRemove();
      }}
    >
      <MenuTrigger
        render={
          <Button variant="ghost" size="icon-sm" aria-label={t("ruleActions")}>
            <MoreHorizontal />
          </Button>
        }
      />
      <MenuContent align="end">
        <MenuItem value="remove" danger>
          <Trash2 />
          {t("removeRule")}
        </MenuItem>
      </MenuContent>
    </Menu>
  );
}
