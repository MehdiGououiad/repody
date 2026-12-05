import "server-only";

import { cache } from "react";
import { coreOrigin, legacyIdpConfigured } from "@/lib/api/backend-origin";
import { oidcEnabled } from "@/lib/auth/server";
import type { EntitlementState } from "./entitlements";
import { moduleAvailability } from "./module-availability";

export const fetchEntitlements = cache(async (): Promise<EntitlementState> => ({
  ...(await moduleAvailability()),
  coreEnabled: Boolean(coreOrigin()),
  legacyIdpEnabled: legacyIdpConfigured(),
  oidcEnabled,
}));
