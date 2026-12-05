"use client";

import { createContext, use } from "react";
import {
  hasCore,
  hasLegacyIdp,
  hasModule,
  showModuleSwitcher,
  type EntitlementState,
  type ModuleId,
} from "./entitlements";

const DEFAULT_ENTITLEMENTS: EntitlementState = {
  status: "active",
  modules: ["idp"],
  warning: null,
  coreEnabled: false,
  oidcEnabled: false,
};

const EntitlementContext = createContext<EntitlementState>(DEFAULT_ENTITLEMENTS);

export const EntitlementProvider = EntitlementContext;

export function useEntitlements(): EntitlementState {
  return use(EntitlementContext);
}

export function useHasModule(module: ModuleId): boolean {
  return hasModule(use(EntitlementContext), module);
}

export function useHasLegacyIdp(): boolean {
  return hasLegacyIdp(use(EntitlementContext));
}

export function useShowModuleSwitcher(): boolean {
  return showModuleSwitcher(use(EntitlementContext));
}

export function useHasCore(): boolean {
  return hasCore(use(EntitlementContext));
}

export function useOidcEnabled(): boolean {
  return Boolean(use(EntitlementContext).oidcEnabled);
}
