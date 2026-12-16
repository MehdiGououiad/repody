"use client";

import { LayoutTemplate } from "lucide-react";
import { useRouter } from "next/navigation";
import { useTranslations } from "next-intl";
import { Button } from "@/components/ui/button";
import { Menu, MenuContent, MenuItem, MenuTrigger } from "@/components/ui/menu";
import { TEMPLATE_IDS } from "@/lib/workflow/templates";

/** Start a workflow from a ready-made one: its fields and checks are filled in. */
export function TemplateMenu({ size }: Readonly<{ size?: "sm" }>) {
  const t = useTranslations("workflows.templates");
  const router = useRouter();
  return (
    <Menu onAction={(id) => router.push(`/workflows/new?template=${id}`)}>
      <MenuTrigger
        render={
          <Button variant="secondary" size={size}>
            <LayoutTemplate aria-hidden />
            {t("start")}
          </Button>
        }
      />
      <MenuContent align="end">
        {TEMPLATE_IDS.map((id) => (
          <MenuItem key={id} value={id}>
            {t(id)}
          </MenuItem>
        ))}
      </MenuContent>
    </Menu>
  );
}
