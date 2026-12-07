import { hasModule, type EntitlementState, type ModuleId } from "./entitlements";

export type WorkspaceId = "hub" | "idp" | "fraud" | "cases";

export type ModuleManifest = {
  id: ModuleId;
  labelKey: string;
  basePath: string;
};

const VALID_MODULES = new Set<ModuleId>(["idp", "fraud", "operator"]);

export const PLATFORM_MANIFESTS: readonly ModuleManifest[] = [
  {
    id: "idp",
    labelKey: "idp",
    basePath: "/workflows",
  },
  {
    id: "fraud",
    labelKey: "fraud",
    basePath: "/fraud",
  },
];

export function parseEnvModules(raw: string | undefined): ModuleId[] {
  if (!raw?.trim()) return [];
  const unique: ModuleId[] = [];
  for (const part of raw.split(",")) {
    const candidate = part.trim().toLowerCase() as ModuleId;
    if (VALID_MODULES.has(candidate) && !unique.includes(candidate)) {
      unique.push(candidate);
    }
  }
  return unique;
}

export function resolveActiveWorkspace(pathname: string, state: EntitlementState): WorkspaceId {
  if (pathname === "/hub" || pathname.startsWith("/hub/")) return "hub";
  if (pathname === "/fraud" || pathname.startsWith("/fraud/")) return "fraud";
  if (pathname === "/cases" || pathname.startsWith("/cases/")) return "cases";
  if (hasModule(state, "idp")) return "idp";
  if (hasModule(state, "fraud")) return "fraud";
  return "cases";
}
