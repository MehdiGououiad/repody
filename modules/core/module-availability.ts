import { coreOrigin } from "@/lib/api/backend-origin";
import type { EntitlementState, ModuleId } from "./entitlements";
import { parseEnvModules } from "./manifests";

type Availability = Pick<EntitlementState, "status" | "modules">;
const unavailable: Availability = { status: "unconfigured", modules: [] };
const refreshInterval = 5_000;
let snapshot: { value: Availability; expiresAt: number } | undefined;
let refreshing: Promise<Availability> | undefined;

export function isModuleInstalled(module: ModuleId): boolean {
  const config = process.env.REPODY_ENABLED_MODULES;
  return config === undefined || parseEnvModules(config).includes(module);
}

async function readAvailability(origin: string): Promise<Availability> {
  try {
    const response = await fetch(`${origin}/v1/platform/modules`, {
      cache: "no-store",
      signal: AbortSignal.timeout(500),
    });
    if (response.ok) {
      const state = (await response.json()) as Availability;
      return { ...state, modules: state.modules.filter(isModuleInstalled) };
    }
  } catch {
    // Core is authoritative for module licenses when it is configured.
  }
  return unavailable;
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

  if (snapshot && snapshot.expiresAt > Date.now()) return Promise.resolve(snapshot.value);
  refreshing ??= readAvailability(origin).then((value) => {
    const ttl = value === unavailable ? 500 : refreshInterval;
    snapshot = { value, expiresAt: Date.now() + ttl };
    refreshing = undefined;
    return value;
  });
  return refreshing;
}
