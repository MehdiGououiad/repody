import { getTranslations } from "next-intl/server";
import { AccessProvider } from "@/components/auth/access-context";
import { AccountProvider } from "@/components/auth/account-context";
import { SessionScopeSync } from "@/components/auth/session-scope-sync";
import { CreditsDialog } from "@/components/credits/credits-dialog";
import { Overlays } from "@/components/ui/overlays";
import { fetchCoreAccess } from "@/lib/api/core-server";
import type { Account } from "@/lib/auth/account";
import { creditsContact } from "@/lib/credits/contact";
import { EntitlementProvider } from "@/modules/core/entitlement-context";
import { fetchEntitlements } from "@/modules/core/server-entitlements";
import { AppSidebar } from "./app-sidebar";
import { CreditsBanner } from "./credits-banner";
import { GlobalShortcuts } from "./global-shortcuts";
import { MobileNav } from "./mobile-nav";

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
  const [t, entitlements, access] = await Promise.all([
    getTranslations("common"),
    fetchEntitlements(),
    fetchCoreAccess(),
  ]);

  return (
    <AccountProvider value={account}>
      <EntitlementProvider value={entitlements}>
        <AccessProvider value={access}>
          <SessionScopeSync subject={access.subject} />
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
              <CreditsBanner access={access} />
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
          <CreditsDialog contact={creditsContact()} />
        </AccessProvider>
      </EntitlementProvider>
    </AccountProvider>
  );
}
