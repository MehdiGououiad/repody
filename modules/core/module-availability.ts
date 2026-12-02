import { coreOrigin } from "@/lib/api/backend-origin";
import type { EntitlementState, ModuleId } from "./entitlements";
import { parseEnvModules } from "./manifests";

type Availability = Pick<EntitlementState, "status" | "modules">;
const unavailable: Availability = { status: "unconfigured", modules: [] };
const refreshInterval = 5_000;
const staleGraceMs = 30_000;
let snapshot: { value: Availability; expiresAt: number; fetchedAt: number } | undefined;
let refreshing: Promise<Availability> | undefined;

export function isModuleInstalled(module: ModuleId): boolean {
  const config = process.env.REPODY_ENABLED_MODULES;
  return config === undefined || parseEnvModules(config).includes(module);
}

async function readAvailability(origin: string): Promise<Availability | null> {
  try {
    const response = await fetch(`${origin}/v1/platform/modules`, {
      cache: "no-store",
      signal: AbortSignal.timeout(2_500),
    });
    if (response.ok) {
      const state = (await response.json()) as Availability;
      return { ...state, modules: state.modules.filter(isModuleInstalled) };
    }
  } catch {
    // Core is authoritative for module licenses when it is configured.
  }
  return null;
}

export function moduleAvailability(): Promise<Availability> {
  const origin = coreOrigin();
  if (!origin) {
    const configured = process.env.REPODY_ENABLED_MODULES;
    return Promise.resolve({
      status: "active",
      modules: configured === undefined ? ["idp"] : parseEnvModules(configured),
    });
  }

  const now = Date.now();
  if (snapshot && snapshot.expiresAt > now) return Promise.resolve(snapshot.value);
  refreshing ??= readAvailability(origin).then((fresh) => {
    const fetchedAt = Date.now();
    if (fresh) {
      snapshot = { value: fresh, expiresAt: fetchedAt + refreshInterval, fetchedAt };
      refreshing = undefined;
      return fresh;
    }
    if (
      snapshot &&
      snapshot.value !== unavailable &&
      fetchedAt - snapshot.fetchedAt < staleGraceMs
    ) {
      snapshot = { ...snapshot, expiresAt: fetchedAt + 1_000 };
      refreshing = undefined;
      return snapshot.value;
    }
    snapshot = { value: unavailable, expiresAt: fetchedAt + 1_000, fetchedAt };
    refreshing = undefined;
    return unavailable;
  });
  return refreshing;
}
