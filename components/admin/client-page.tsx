"use client";

import { useInfiniteQuery, useMutation, useQuery } from "@tanstack/react-query";
import { toast } from "@ui-sdk/react/toast";
import { Coins, MoreHorizontal, UserPlus } from "lucide-react";
import { useFormatter, useTranslations } from "next-intl";
import { useState } from "react";
import { EventsSection } from "@/components/admin/admin-area";
import {
  GrantDialog,
  InviteUserDialog,
  PasswordDialog,
  RoleSelect,
  useRefreshAdmin,
} from "@/components/admin/admin-dialogs";
import { Crumb, Page, Section } from "@/components/layout/page";
import { Button } from "@/components/ui/button";
import { Menu, MenuContent, MenuItem, MenuSeparator, MenuTrigger } from "@/components/ui/menu";
import { confirmAction } from "@/components/ui/overlays";
import { Skeleton } from "@/components/ui/skeleton";
import { StatusGlyph } from "@/components/ui/status-glyph";
import {
  ADMIN_QUERY,
  coreAdmin,
  type ClientUser,
  type TemporaryPassword,
} from "@/lib/api/core-admin";
import { useErrorMessage } from "@/lib/hooks/use-error-message";
import { cn } from "@/lib/utils";

const th = "h-8 px-3 text-start text-xs font-medium text-ink-3";
const td = "h-9 px-3 text-[13px]";

export function ClientPage({ account }: { account: string }) {
  const t = useTranslations("admin");
  const errorMessage = useErrorMessage();
  const format = useFormatter();
  const members = useInfiniteQuery({
    queryKey: [ADMIN_QUERY, "members", account],
    initialPageParam: 0,
    queryFn: ({ pageParam }) => coreAdmin.members(account, pageParam),
    getNextPageParam: (page) => page.next_offset,
  });
  const credits = useQuery({
    queryKey: [ADMIN_QUERY, "credits", account],
    queryFn: () => coreAdmin.credits(account),
  });
  const [inviting, setInviting] = useState(false);
  const [granting, setGranting] = useState(false);
  const [password, setPassword] = useState<TemporaryPassword | null>(null);
  const users = members.data?.pages.flatMap((page) => page.members);
  const usage = credits.data;
  return (
    <Page
      trail={<Crumb href="/admin">{t("title")}</Crumb>}
      title={account}
      actions={
        members.data ? (
          <>
            <Button size="sm" onClick={() => setGranting(true)}>
              <Coins aria-hidden />
              {t("grantCredits")}
            </Button>
            <Button size="sm" variant="primary" onClick={() => setInviting(true)}>
              <UserPlus aria-hidden />
              {t("inviteUser")}
            </Button>
          </>
        ) : null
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
        <Section title={t("users")}>
          {members.error ? (
            <p className="text-[13px] text-fail-ink">{errorMessage(members.error, t("failed"))}</p>
          ) : null}
          {users ? (
            <UsersTable account={account} users={users} onPassword={setPassword} />
          ) : !members.error ? (
            <Skeleton.Lines count={4} />
          ) : null}
          {members.hasNextPage ? (
            <Button
              size="sm"
              variant="ghost"
              disabled={members.isFetchingNextPage}
              onClick={() => void members.fetchNextPage()}
            >
              {t("loadMore")}
            </Button>
          ) : null}
        </Section>
        <EventsSection account={account} />
      </div>
      <InviteUserDialog
        account={account}
        open={inviting}
        onOpenChange={setInviting}
        onInvited={setPassword}
      />
      <GrantDialog account={account} open={granting} onOpenChange={setGranting} />
      <PasswordDialog result={password} onClose={() => setPassword(null)} />
    </Page>
  );
}

function UsersTable({
  account,
  users,
  onPassword,
}: {
  account: string;
  users: ClientUser[];
  onPassword: (result: TemporaryPassword) => void;
}) {
  const t = useTranslations("admin");
  if (!users.length) return <p className="text-[13px] text-ink-3">{t("noUsers")}</p>;
  return (
    <div className="overflow-x-auto rounded-lg shadow-panel">
      <table className="w-full border-collapse">
        <thead className="border-b border-line bg-raised">
          <tr>
            <th className={th}>{t("email")}</th>
            <th className={th}>{t("name")}</th>
            <th className={th}>{t("role")}</th>
            <th className={th}>{t("status")}</th>
            <th className={th}>
              <span className="sr-only">{t("userActions")}</span>
            </th>
          </tr>
        </thead>
        <tbody className="divide-y divide-line">
          {users.map((user) => (
            <UserRow key={user.id} account={account} user={user} onPassword={onPassword} />
          ))}
        </tbody>
      </table>
    </div>
  );
}

function UserRow({
  account,
  user,
  onPassword,
}: {
  account: string;
  user: ClientUser;
  onPassword: (result: TemporaryPassword) => void;
}) {
  const t = useTranslations("admin");
  const tCommon = useTranslations("common");
  const errorMessage = useErrorMessage();
  const refresh = useRefreshAdmin();
  const onError = (e: unknown) => toast.error(errorMessage(e, t("failed")));
  const change = useMutation({
    mutationFn: (body: Parameters<typeof coreAdmin.changeMember>[2]) =>
      coreAdmin.changeMember(account, user.id, body),
    onSuccess: () => void refresh(),
    onError,
  });
  const reset = useMutation({
    mutationFn: async () => onPassword(await coreAdmin.resetPassword(account, user.id)),
    onError,
  });
  const remove = useMutation({
    mutationFn: () => coreAdmin.removeMember(account, user.id),
    onSuccess: () => {
      toast.success(t("userRemoved", { email: user.email }));
      void refresh();
    },
    onError,
  });
  const name = [user.first_name, user.last_name].filter(Boolean).join(" ");
  return (
    <tr className="hover:bg-hover">
      <td className={cn(td, "text-ink")}>{user.email}</td>
      <td className={cn(td, "text-ink-2")}>{name || "—"}</td>
      <td className={td}>
        <RoleSelect
          value={user.role ?? undefined}
          label={t("roleOf", { email: user.email })}
          disabled={change.isPending}
          onValueChange={async (role) => {
            if (role === user.role) return;
            const yes = await confirmAction({
              title: t("roleConfirmTitle", { email: user.email }),
              description: t("roleConfirmHint", { role: t(`roles.${role}`) }),
              confirmLabel: tCommon("confirm"),
              cancelLabel: tCommon("cancel"),
            });
            if (yes) change.mutate({ role });
          }}
        />
      </td>
      <td className={td}>
        <span className="inline-flex items-center gap-1.5 text-ink-2">
          <StatusGlyph status={user.enabled ? "passed" : "skipped"} className="size-3.5" />
          {user.enabled ? t("active") : t("disabled")}
        </span>
      </td>
      {/* oxlint-disable-next-line jsx-a11y/control-has-associated-label -- a cell, not a control; its menu button has its own aria-label. */}
      <td className={cn(td, "text-end")}>
        <Menu>
          <MenuTrigger
            render={
              <Button
                size="icon-xs"
                variant="ghost"
                aria-label={t("actionsFor", { email: user.email })}
              />
            }
          >
            <MoreHorizontal aria-hidden />
          </MenuTrigger>
          <MenuContent>
            <MenuItem
              data-agent-confirm={t("resetConfirm", { email: user.email })}
              onClick={async () => {
                const yes = await confirmAction({
                  title: t("resetPassword"),
                  description: t("resetConfirm", { email: user.email }),
                  confirmLabel: t("resetPassword"),
                  cancelLabel: tCommon("cancel"),
                  danger: true,
                });
                if (yes) reset.mutate();
              }}
            >
              {t("resetPassword")}
            </MenuItem>
            <MenuItem
              onClick={async () => {
                const yes = await confirmAction({
                  title: user.enabled ? t("disable") : t("enable"),
                  description: t(user.enabled ? "disableConfirm" : "enableConfirm", {
                    email: user.email,
                  }),
                  confirmLabel: user.enabled ? t("disable") : t("enable"),
                  cancelLabel: tCommon("cancel"),
                  danger: user.enabled,
                });
                if (yes) change.mutate({ enabled: !user.enabled });
              }}
            >
              {user.enabled ? t("disable") : t("enable")}
            </MenuItem>
            <MenuSeparator />
            <MenuItem
              danger
              onClick={async () => {
                const yes = await confirmAction({
                  title: t("removeTitle", { email: user.email }),
                  description: t("removeHint", { account }),
                  confirmLabel: t("remove"),
                  cancelLabel: tCommon("cancel"),
                  danger: true,
                });
                if (yes) remove.mutate();
              }}
            >
              {t("remove")}
            </MenuItem>
          </MenuContent>
        </Menu>
      </td>
    </tr>
  );
}
