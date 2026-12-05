import { unstable_rethrow } from "next/navigation";
import { getTranslations } from "next-intl/server";
import { AccessProvider } from "@/components/auth/access-context";
import { AccountProvider } from "@/components/auth/account-context";
import { CreditsDialog } from "@/components/credits/credits-dialog";
import { Overlays } from "@/components/ui/overlays";
import { fetchCoreActor } from "@/lib/api/core-server";
import { fetchAccess } from "@/lib/api/server";
import type { Account } from "@/lib/auth/account";
import { creditsContact } from "@/lib/credits/contact";
import type { Access } from "@/lib/types";
import { EntitlementProvider } from "@/modules/core/entitlement-context";
import { hasLegacyIdp, hasModule } from "@/modules/core/entitlements";
import { fetchEntitlements } from "@/modules/core/server-entitlements";
import { AppSidebar } from "./app-sidebar";
import { CreditsBanner } from "./credits-banner";
import { GlobalShortcuts } from "./global-shortcuts";
import { MobileNav } from "./mobile-nav";

const NO_IDP_ACCESS: Access = { roles: [], permissions: [], credits: null };

/**
 * The inverted L: the sidebar sits on the canvas and recedes; the page sits on its own panel,
 * the brightest surface, where the work happens.
 */
export async function AppShell({
  account,
  children,
}: {
  account: Promise<Account | null>;
  children: React.ReactNode;
}) {
  const [t, entitlements] = await Promise.all([getTranslations("common"), fetchEntitlements()]);
  const hasIdp = hasModule(entitlements, "idp");
  const legacyIdp = hasLegacyIdp(entitlements);
  const [access, coreActor] = await Promise.all([
    legacyIdp ? fetchAccess() : NO_IDP_ACCESS,
    entitlements.coreEnabled
      ? fetchCoreActor().catch((error) => {
          unstable_rethrow(error);
          return null;
        })
      : null,
  ]);

  return (
    <AccountProvider value={account}>
      <EntitlementProvider value={entitlements}>
        <AccessProvider
          value={{
            ...access,
            permissions: [
              ...access.permissions.filter((permission) => permission !== "clients:manage"),
              ...(coreActor?.can_manage_clients ? (["clients:manage"] as const) : []),
            ],
            coreWorkflows:
              hasIdp && coreActor ? { canEdit: coreActor.can_edit_workflows } : undefined,
          }}
        >
          <a
            href="#main-content"
            className="sr-only focus:not-sr-only focus:absolute focus:start-3 focus:top-3 focus:z-[100] focus:rounded-md focus:bg-overlay focus:px-3 focus:py-2 focus:text-sm focus:shadow-pop"
          >
            {t("skipToContent")}
          </a>
          <div className="flex h-dvh overflow-hidden bg-canvas">
            <AppSidebar />
            <div className="flex min-w-0 flex-1 flex-col md:py-1.5 md:pe-1.5">
              <MobileNav />
              {legacyIdp ? <CreditsBanner access={access} /> : null}
              <main
                id="main-content"
                className="relative min-h-0 flex-1 overflow-y-auto overscroll-contain bg-panel md:rounded-lg md:shadow-panel"
              >
                {children}
              </main>
            </div>
          </div>
          <GlobalShortcuts />
          <Overlays />
          {legacyIdp ? <CreditsDialog contact={creditsContact()} /> : null}
        </AccessProvider>
      </EntitlementProvider>
    </AccountProvider>
  );
}
