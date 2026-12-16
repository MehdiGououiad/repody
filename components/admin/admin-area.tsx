"use client";

import { useInfiniteQuery, useQuery } from "@tanstack/react-query";
import { Plus } from "lucide-react";
import Link from "next/link";
import { useFormatter, useTranslations } from "next-intl";
import { useState } from "react";
import { NewClientDialog } from "@/components/admin/admin-dialogs";
import { RequestsSection } from "@/components/admin/requests-section";
import { Section } from "@/components/layout/page";
import { Person } from "@/components/shared/person";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { ADMIN_QUERY, coreAdmin } from "@/lib/api/core-admin";
import type { AuditEventResponse } from "@/lib/api/generated/core/model";
import { useErrorMessage } from "@/lib/hooks/use-error-message";

const EVENT_LABELS = {
  "tenant.provisioned": "client_created",
  "tenant.member.invited": "user_invited",
  "tenant.member.updated": "user_updated",
  "tenant.member.password_reset": "user_password_reset",
  "tenant.member.removed": "user_removed",
  "credits.granted": "credits_granted",
  "access.approved": "request_approved",
  "access.declined": "request_declined",
} as const;

export function AdminArea() {
  const t = useTranslations("admin");
  const errorMessage = useErrorMessage();
  const tenants = useInfiniteQuery({
    queryKey: [ADMIN_QUERY, "tenants"],
    initialPageParam: 0,
    queryFn: ({ pageParam }) => coreAdmin.tenants(pageParam),
    getNextPageParam: (page) => page.next_offset,
  });
  const [creating, setCreating] = useState(false);
  const clients = tenants.data?.pages.flatMap((page) => page.tenants);
  return (
    <div className="flex flex-col gap-10">
      <Section
        title={t("clients")}
        actions={
          <Button
            variant="primary"
            size="sm"
            disabled={!tenants.data}
            onClick={() => setCreating(true)}
          >
            <Plus aria-hidden />
            {t("newClient")}
          </Button>
        }
      >
        {tenants.error ? (
          <p className="text-[13px] text-fail-ink">{errorMessage(tenants.error, t("failed"))}</p>
        ) : null}
        {clients ? (
          clients.length ? (
            <ul className="divide-y divide-line rounded-lg shadow-panel">
              {clients.map(({ account_id }) => (
                <li key={account_id}>
                  <Link
                    href={`/admin/clients/${encodeURIComponent(account_id)}`}
                    className="block rounded-md px-3 py-2 text-[13px] font-medium text-ink hover:bg-hover hover:underline"
                  >
                    {account_id}
                  </Link>
                </li>
              ))}
            </ul>
          ) : (
            <p className="text-[13px] text-ink-3">{t("noClients")}</p>
          )
        ) : !tenants.error ? (
          <Skeleton.Lines count={4} />
        ) : null}
        {tenants.hasNextPage ? (
          <Button
            size="sm"
            variant="ghost"
            disabled={tenants.isFetchingNextPage}
            onClick={() => void tenants.fetchNextPage()}
          >
            {t("loadMore")}
          </Button>
        ) : null}
      </Section>
      <RequestsSection />
      <EventsSection />
      <NewClientDialog open={creating} onOpenChange={setCreating} />
    </div>
  );
}

export function EventsSection({ account }: { account?: string }) {
  const t = useTranslations("admin");
  const errorMessage = useErrorMessage();
  const events = useQuery({
    queryKey: [ADMIN_QUERY, "events", account],
    queryFn: () => coreAdmin.events(account),
  });
  return (
    <Section title={t("auditLog")} hint={t("auditLogHint")}>
      {events.error ? (
        <p className="text-[13px] text-fail-ink">{errorMessage(events.error, t("failed"))}</p>
      ) : events.data ? (
        events.data.length ? (
          <ul className="divide-y divide-line rounded-lg shadow-panel">
            {events.data.map((event) => (
              <EventRow key={event.id} event={event} />
            ))}
          </ul>
        ) : (
          <p className="text-[13px] text-ink-3">{t("noEvents")}</p>
        )
      ) : (
        <Skeleton.Lines count={4} />
      )}
    </Section>
  );
}

function EventRow({ event }: { event: AuditEventResponse }) {
  const t = useTranslations("admin");
  const format = useFormatter();
  const label = EVENT_LABELS[event.action as keyof typeof EVENT_LABELS];
  const amount = event.detail?.amount;
  return (
    <li className="flex min-h-9 flex-wrap items-center gap-x-3 gap-y-0.5 px-3 py-1.5 text-[13px]">
      <span className="text-ink">{label ? t(`actions.${label}`) : event.action}</span>
      {event.account_id ? (
        <span className="font-mono text-xs text-ink-2">{event.account_id}</span>
      ) : null}
      <span className="text-xs text-ink-3">
        <Person id={event.actor_sub} />
      </span>
      {typeof amount === "number" ? (
        <span className="tabular-nums text-ink-2">{format.number(amount)}</span>
      ) : null}
      <time dateTime={event.created_at} className="ms-auto text-xs text-ink-3 tabular-nums">
        {format.dateTime(new Date(event.created_at), { dateStyle: "medium", timeStyle: "short" })}
      </time>
    </li>
  );
}
