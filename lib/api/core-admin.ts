"use client";

import { coreClient, unwrapCore } from "@/lib/api/core-client";
import type {
  AccessRequest,
  AdminEvent,
  ClientRole,
  ClientUser,
  CoreSchema,
  TemporaryPassword,
} from "@/lib/types";

export type { AccessRequest, AdminEvent, ClientRole, ClientUser, TemporaryPassword };

export const ADMIN_QUERY = "core-admin";
const PAGE_SIZE = 50;

export const coreAdmin = {
  async tenants(offset: number): Promise<CoreSchema["TenantPage"]> {
    return unwrapCore(
      await coreClient.GET("/v1/admin/tenants", {
        params: { query: { offset, limit: PAGE_SIZE } },
      }),
    );
  },

  async createTenant(slug: string): Promise<CoreSchema["Tenant"]> {
    return unwrapCore(
      await coreClient.PUT("/v1/admin/tenants/{account_id}", {
        params: { path: { account_id: `client-${slug}` } },
      }),
    );
  },

  async members(account: string, offset: number): Promise<CoreSchema["TenantMemberPage"]> {
    return unwrapCore(
      await coreClient.GET("/v1/admin/tenants/{account_id}/members", {
        params: { path: { account_id: account }, query: { offset, limit: PAGE_SIZE } },
      }),
    );
  },

  async invite(
    account: string,
    body: CoreSchema["TenantMemberInvite"],
  ): Promise<TemporaryPassword> {
    return unwrapCore(
      await coreClient.POST("/v1/admin/tenants/{account_id}/members", {
        params: { path: { account_id: account } },
        body,
      }),
    );
  },

  async changeMember(
    account: string,
    member: string,
    body: CoreSchema["TenantMemberChange"],
  ): Promise<ClientUser> {
    return unwrapCore(
      await coreClient.PATCH("/v1/admin/tenants/{account_id}/members/{user_id}", {
        params: { path: { account_id: account, user_id: member } },
        body,
      }),
    );
  },

  async resetPassword(account: string, member: string): Promise<TemporaryPassword> {
    return unwrapCore(
      await coreClient.POST("/v1/admin/tenants/{account_id}/members/{user_id}/password", {
        params: { path: { account_id: account, user_id: member } },
      }),
    );
  },

  async removeMember(account: string, member: string): Promise<void> {
    unwrapCore(
      await coreClient.DELETE("/v1/admin/tenants/{account_id}/members/{user_id}", {
        params: { path: { account_id: account, user_id: member } },
      }),
    );
  },

  async credits(account: string): Promise<CoreSchema["AccountUsage"] | null> {
    const usage = unwrapCore(
      await coreClient.GET("/v1/credits/usage", {
        params: { query: { account_id: account } },
      }),
    );
    return usage.accounts[0] ?? null;
  },

  async grant(
    body: CoreSchema["CreditGrantRequest"],
    idempotencyKey: string,
  ): Promise<CoreSchema["CreditGrant"]> {
    return unwrapCore(
      await coreClient.POST("/v1/credits/grants", {
        params: { header: { "Idempotency-Key": idempotencyKey } },
        body,
      }),
    );
  },

  async requests(offset: number): Promise<{ items: AccessRequest[]; next_offset: number | null }> {
    const items = unwrapCore(
      await coreClient.GET("/v1/admin/requests", {
        params: { query: { offset, limit: PAGE_SIZE } },
      }),
    );
    return { items, next_offset: items.length === PAGE_SIZE ? offset + PAGE_SIZE : null };
  },

  async approve(
    id: string,
    body: CoreSchema["ApproveAccessRequest"],
  ): Promise<CoreSchema["AccessApproval"]> {
    return unwrapCore(
      await coreClient.POST("/v1/admin/requests/{request_id}/approve", {
        params: { path: { request_id: id } },
        body,
      }),
    );
  },

  async decline(id: string): Promise<AccessRequest> {
    return unwrapCore(
      await coreClient.POST("/v1/admin/requests/{request_id}/decline", {
        params: { path: { request_id: id } },
        body: { note: "" },
      }),
    );
  },

  async events(account?: string): Promise<AdminEvent[]> {
    return unwrapCore(
      await coreClient.GET("/v1/admin/events", {
        params: { query: account ? { account_id: account } : {} },
      }),
    );
  },
};
