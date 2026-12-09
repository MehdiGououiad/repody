"use client";

import {
  approve,
  decline,
  listRequests,
} from "@/lib/api/generated/core/access-requests/access-requests";
import { getCreditUsage, grantCredits } from "@/lib/api/generated/core/credits/credits";
import {
  changeMember,
  ensureTenant,
  inviteMember,
  listEvents,
  listMembers,
  listTenants,
  removeMember,
  resetMemberPassword,
} from "@/lib/api/generated/core/tenant-administration/tenant-administration";
import type { CreditGrantRequest } from "@/lib/api/generated/core/model";
import type {
  AccessRequest,
  AdminEvent,
  ClientRole,
  ClientUser,
  TemporaryPassword,
} from "@/lib/types";

export type { AccessRequest, AdminEvent, ClientRole, ClientUser, TemporaryPassword };

/** Prefix of every admin query key, so one invalidation refreshes the whole admin area. */
export const ADMIN_QUERY = "core-admin";
const PAGE_SIZE = 50;

/** The platform admin's calls, paged by `offset` for the admin area's infinite lists. */
export const coreAdmin = {
  tenants: (offset: number) => listTenants({ offset, limit: PAGE_SIZE }),
  createTenant: (slug: string) => ensureTenant(`client-${slug}`),
  members: (account: string, offset: number) => listMembers(account, { offset, limit: PAGE_SIZE }),
  invite: inviteMember,
  changeMember,
  resetPassword: resetMemberPassword,
  removeMember,

  async credits(account: string) {
    const usage = await getCreditUsage({ account_id: account });
    return usage.accounts[0] ?? null;
  },

  grant: (body: CreditGrantRequest, idempotencyKey: string) =>
    grantCredits(body, { headers: { "Idempotency-Key": idempotencyKey } }),

  async requests(offset: number): Promise<{ items: AccessRequest[]; next_offset: number | null }> {
    const items = await listRequests({ offset, limit: PAGE_SIZE });
    return { items, next_offset: items.length === PAGE_SIZE ? offset + PAGE_SIZE : null };
  },

  approve,
  decline: (id: string) => decline(id, { note: "" }),
  events: (account?: string): Promise<AdminEvent[]> =>
    listEvents(account ? { account_id: account } : {}),
};
