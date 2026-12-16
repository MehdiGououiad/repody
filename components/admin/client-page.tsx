"use client";

import { useQuery } from "@tanstack/react-query";
import { Coins } from "lucide-react";
import { useFormatter, useTranslations } from "next-intl";
import { useState } from "react";
import { EventsSection } from "@/components/admin/admin-area";
import { GrantDialog } from "@/components/admin/admin-dialogs";
import { TeamSection } from "@/components/admin/team-section";
import { Crumb, Page, Section } from "@/components/layout/page";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { ADMIN_QUERY, coreAdmin } from "@/lib/api/core-admin";
import { useErrorMessage } from "@/lib/hooks/use-error-message";

export function ClientPage({ account }: { account: string }) {
  const t = useTranslations("admin");
  const errorMessage = useErrorMessage();
  const format = useFormatter();
  const credits = useQuery({
    queryKey: [ADMIN_QUERY, "credits", account],
    queryFn: () => coreAdmin.credits(account),
  });
  const [granting, setGranting] = useState(false);
  const usage = credits.data;
  return (
    <Page
      trail={<Crumb href="/admin">{t("title")}</Crumb>}
      title={account}
      actions={
        <Button size="sm" onClick={() => setGranting(true)}>
          <Coins aria-hidden />
          {t("grantCredits")}
        </Button>
      }
    >
      <div className="flex flex-col gap-8">
        <Section title={t("credits")}>
          {credits.error ? (
            <p className="text-[13px] text-fail-ink">{errorMessage(credits.error, t("failed"))}</p>
          ) : credits.isPending ? (
            <Skeleton.Lines count={2} />
          ) : (
            <dl className="grid grid-cols-2 gap-px overflow-hidden rounded-lg bg-line shadow-panel sm:grid-cols-4">
              {(
                [
                  [t("balance"), usage?.balance ?? 0],
                  [t("coreAvailable"), usage?.available ?? 0],
                  [t("coreHeld"), usage?.held ?? 0],
                  [t("corePages"), usage?.pages_charged ?? 0],
                ] as const
              ).map(([label, value]) => (
                <div key={label} className="bg-panel px-4 py-3">
                  <dt className="text-xs text-ink-3">{label}</dt>
                  <dd className="mt-1 text-[22px] font-semibold tabular-nums text-ink">
                    {format.number(value)}
                  </dd>
                </div>
              ))}
            </dl>
          )}
        </Section>
        <TeamSection account={account} title={t("users")} />
        <EventsSection account={account} />
      </div>
      <GrantDialog account={account} open={granting} onOpenChange={setGranting} />
    </Page>
  );
}
