"use client";

import { coreFetch, coreFetchJson } from "@/lib/api/core-fetch";
import type { components } from "@/lib/api/generated/core-schema";

type Schema = components["schemas"];
export type ClientUser = Schema["TenantMember"];
export type ClientRole = NonNullable<ClientUser["role"]>;
export type TemporaryPassword = Schema["TenantMemberCredential"];
export type AccessRequest = Schema["AccessRequestView"];

export const ADMIN_QUERY = "core-admin";
const BASE = "/api/core/v1";
const TENANTS = `${BASE}/admin/tenants`;
const REQUESTS = `${BASE}/admin/requests`;
const PAGE_SIZE = 50;

const memberPath = (account: string, member?: string) =>
  `${TENANTS}/${encodeURIComponent(account)}/members${member ? `/${encodeURIComponent(member)}` : ""}`;

function json(method: "POST" | "PATCH", body: object): RequestInit {
  return { method, headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) };
}

export const coreAdmin = {
  tenants: (offset: number) =>
    coreFetchJson<Schema["TenantPage"]>(`${TENANTS}?offset=${offset}&limit=${PAGE_SIZE}`),
  createTenant: (slug: string) =>
    coreFetchJson<Schema["Tenant"]>(`${TENANTS}/client-${encodeURIComponent(slug)}`, {
      method: "PUT",
    }),
  members: (account: string, offset: number) =>
    coreFetchJson<Schema["TenantMemberPage"]>(
      `${memberPath(account)}?offset=${offset}&limit=${PAGE_SIZE}`,
    ),
  invite: (account: string, body: Schema["TenantMemberInvite"]) =>
    coreFetchJson<TemporaryPassword>(memberPath(account), json("POST", body)),
  changeMember: (account: string, member: string, body: Schema["TenantMemberChange"]) =>
    coreFetchJson<ClientUser>(memberPath(account, member), json("PATCH", body)),
  resetPassword: (account: string, member: string) =>
    coreFetchJson<TemporaryPassword>(`${memberPath(account, member)}/password`, { method: "POST" }),
  removeMember: (account: string, member: string) =>
    coreFetch(memberPath(account, member), { method: "DELETE" }),
  async credits(account: string) {
    const usage = await coreFetchJson<Schema["CreditUsage"]>(
      `${BASE}/credits/usage?account_id=${encodeURIComponent(account)}`,
    );
    return usage.accounts[0];
  },
  grant: (body: Schema["CreditGrantRequest"], key: string) =>
    coreFetchJson<Schema["CreditGrant"]>(`${BASE}/credits/grants`, {
      ...json("POST", body),
      headers: { "Content-Type": "application/json", "Idempotency-Key": key },
    }),
  async requests(offset: number) {
    const items = await coreFetchJson<AccessRequest[]>(
      `${REQUESTS}?offset=${offset}&limit=${PAGE_SIZE}`,
    );
    return { items, next_offset: items.length === PAGE_SIZE ? offset + PAGE_SIZE : null };
  },
  approve: (id: string, body: Schema["ApproveAccessRequest"]) =>
    coreFetchJson<Schema["AccessApproval"]>(
      `${REQUESTS}/${encodeURIComponent(id)}/approve`,
      json("POST", body),
    ),
  decline: (id: string) =>
    coreFetchJson<AccessRequest>(
      `${REQUESTS}/${encodeURIComponent(id)}/decline`,
      json("POST", { note: "" }),
    ),
  events: (account?: string) =>
    coreFetchJson<Schema["AuditEventResponse"][]>(
      `${BASE}/admin/events${account ? `?account_id=${encodeURIComponent(account)}` : ""}`,
    ),
};
