import "server-only";

import { redirect } from "next/navigation";
import { ApiError } from "@/lib/api/api-error";
import { fetchCoreActor } from "@/lib/api/core-server";

export async function requireAdmin() {
  const actor = await fetchCoreActor().catch((error: unknown) => {
    if (error instanceof ApiError && error.status === 403) return null;
    throw error;
  });
  if (!actor?.can_manage_clients) redirect("/unauthorized");
}
