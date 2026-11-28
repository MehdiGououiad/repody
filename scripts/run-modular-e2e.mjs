#!/usr/bin/env node
/**
 * Self-contained full-stack Phase 1 modular E2E runner.
 *
 * Spins up:
 *  - Live `repody-core` (uvicorn on 127.0.0.1:8101, temp SQLite DB + ephemeral Ed25519 license)
 *  - Live `repody-fraud` (uvicorn on 127.0.0.1:8102, temp SQLite DB + temp artifact dir)
 *  - Live Next.js multi-module server on 127.0.0.1:3105 (`REPODY_ENABLED_MODULES=idp,fraud`)
 *  - Live Next.js Fraud-only server on 127.0.0.1:3106 (`REPODY_ENABLED_MODULES=fraud`)
 *
 * Runs Playwright against `e2e/tests/09-modular-platform.spec.ts` and ALWAYS terminates child
 * processes and removes temporary directories in `finally`.
 */
import { spawn, spawnSync } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { setTimeout as sleep } from "node:timers/promises";
import { fileURLToPath } from "node:url";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const CORE_PORT = 8101;
const FRAUD_PORT = 8102;
const MODULAR_WEB_PORT = 3105;
const FRAUD_ONLY_WEB_PORT = 3106;

const CORE_URL = `http://127.0.0.1:${CORE_PORT}`;
const FRAUD_URL = `http://127.0.0.1:${FRAUD_PORT}`;
const MODULAR_WEB_URL = `http://127.0.0.1:${MODULAR_WEB_PORT}`;
const FRAUD_ONLY_WEB_URL = `http://127.0.0.1:${FRAUD_ONLY_WEB_PORT}`;

const children = [];

function killTree(child) {
  if (!child || child.exitCode !== null || !child.pid) return;
  try {
    if (process.platform === "win32") {
      spawnSync("taskkill", ["/PID", String(child.pid), "/T", "/F"], { stdio: "ignore" });
    } else {
      child.kill("SIGTERM");
    }
  } catch {
    // Best-effort cleanup.
  }
}

function startChild(label, cmd, args, extraEnv = {}) {
  console.log(`[modular-e2e] starting ${label}: ${cmd} ${args.join(" ")}`);
  const child = spawn(cmd, args, {
    cwd: root,
    stdio: ["ignore", "pipe", "pipe"],
    env: { ...process.env, ...extraEnv },
  });
  child.stdout?.on("data", (chunk) => {
    const text = chunk.toString().trim();
    if (text) console.log(`[${label}] ${text}`);
  });
  child.stderr?.on("data", (chunk) => {
    const text = chunk.toString().trim();
    if (text) console.error(`[${label}] ${text}`);
  });
  children.push(child);
  return child;
}

async function waitForReady(url, label, child, timeoutMs = 60_000) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    if (child && child.exitCode !== null) {
      throw new Error(`${label} exited prematurely with code ${child.exitCode}`);
    }
    try {
      const res = await fetch(url, { signal: AbortSignal.timeout(2500), redirect: "manual" });
      if (res.status < 500) {
        console.log(`[modular-e2e] ${label} ready (${res.status}): ${url}`);
        return;
      }
    } catch {
      // Retry until ready.
    }
    await sleep(400);
  }
  throw new Error(`Timed out waiting for ${label} at ${url}`);
}

function ensureStandaloneBuild() {
  const serverPath = path.join(root, ".next", "standalone", "server.js");
  const bunBin = process.env.npm_execpath ?? "bun";
  if (!fs.existsSync(serverPath)) {
    console.log("[modular-e2e] .next/standalone/server.js missing — running `bun run build`...");
    const build = spawnSync(bunBin, ["run", "build"], {
      cwd: root,
      stdio: "inherit",
      env: { ...process.env, BACKEND_URL: "http://127.0.0.1:8000" },
    });
    if (build.status !== 0) {
      throw new Error(`Next.js build failed with exit code ${build.status ?? 1}`);
    }
  }
  const prep = spawnSync(process.execPath, [path.join(root, "scripts", "prepare-standalone.mjs")], {
    cwd: root,
    stdio: "inherit",
  });
  if (prep.status !== 0) {
    throw new Error(`prepare-standalone failed with exit code ${prep.status ?? 1}`);
  }
}

function cleanWebEnv(overrides) {
  const env = { ...process.env };
  for (const key of [
    "INTERNAL_API_URL",
    "API_URL",
    "BACKEND_URL",
    "INTERNAL_CORE_API_URL",
    "CORE_API_URL",
    "INTERNAL_FRAUD_API_URL",
    "FRAUD_API_URL",
    "AUTH_KEYCLOAK_ISSUER",
    "AUTH_KEYCLOAK_INTERNAL_ISSUER",
    "AUTH_KEYCLOAK_ID",
    "AUTH_KEYCLOAK_SECRET",
    "BETTER_AUTH_SECRET",
    "BETTER_AUTH_URL",
    "REPODY_ENABLED_MODULES",
  ]) {
    delete env[key];
  }
  return { ...env, AUDIT_OIDC_ENABLED: "false", NODE_ENV: "production", ...overrides };
}

const tempDir = fs.mkdtempSync(path.join(os.tmpdir(), "repody-modular-e2e-"));
const coreDb = path.join(tempDir, "core.sqlite3");
const fraudDb = path.join(tempDir, "fraud.sqlite3");
const fraudArtifactsDir = path.join(tempDir, "fraud-artifacts");
const helperScript = path.join(root, "e2e", "helpers", "modular_services.py");
const pwConfigPath = path.join(root, "e2e", "helpers", "modular.playwright.config.mjs");

let exitCode = 1;

const onSignal = () => {
  for (const child of children) killTree(child);
  fs.rmSync(tempDir, { recursive: true, force: true });
  process.exit(130);
};
process.on("SIGINT", onSignal);
process.on("SIGTERM", onSignal);

try {
  ensureStandaloneBuild();

  const coreProc = startChild("repody-core", "uv", [
    "run",
    "python",
    helperScript,
    "--service",
    "core",
    "--port",
    String(CORE_PORT),
    "--db",
    coreDb,
    "--modules",
    "idp,fraud",
  ]);

  const fraudProc = startChild("repody-fraud", "uv", [
    "run",
    "python",
    helperScript,
    "--service",
    "fraud",
    "--port",
    String(FRAUD_PORT),
    "--db",
    fraudDb,
    "--artifact-dir",
    fraudArtifactsDir,
  ]);

  await Promise.all([
    waitForReady(`${CORE_URL}/v1/healthz`, "repody-core", coreProc),
    waitForReady(`${FRAUD_URL}/v1/healthz`, "repody-fraud", fraudProc),
  ]);

  const serverEntry = path.join(root, ".next", "standalone", "server.js");

  const webModular = startChild(
    "web-modular",
    process.execPath,
    [serverEntry],
    cleanWebEnv({
      HOSTNAME: "127.0.0.1",
      PORT: String(MODULAR_WEB_PORT),
      INTERNAL_CORE_API_URL: CORE_URL,
      INTERNAL_FRAUD_API_URL: FRAUD_URL,
      REPODY_ENABLED_MODULES: "idp,fraud",
    }),
  );

  const webFraudOnly = startChild(
    "web-fraud-only",
    process.execPath,
    [serverEntry],
    cleanWebEnv({
      HOSTNAME: "127.0.0.1",
      PORT: String(FRAUD_ONLY_WEB_PORT),
      INTERNAL_FRAUD_API_URL: FRAUD_URL,
      REPODY_ENABLED_MODULES: "fraud",
    }),
  );

  await Promise.all([
    waitForReady(`${MODULAR_WEB_URL}/hub`, "web-modular", webModular),
    waitForReady(`${FRAUD_ONLY_WEB_URL}/fraud`, "web-fraud-only", webFraudOnly),
  ]);

  const pwCli = path.join(root, "node_modules", "@playwright", "test", "cli.js");
  const extraArgs = process.argv.slice(2);
  console.log("\n[modular-e2e] Running Playwright modular E2E suite...\n");
  const pw = spawnSync(
    process.execPath,
    [pwCli, "test", "09-modular-platform.spec.ts", "--config", pwConfigPath, ...extraArgs],
    {
      cwd: root,
      stdio: "inherit",
      env: {
        ...process.env,
        E2E_MODULAR_WEB_URL: MODULAR_WEB_URL,
        E2E_FRAUD_ONLY_WEB_URL: FRAUD_ONLY_WEB_URL,
        E2E_CORE_URL: CORE_URL,
        E2E_FRAUD_URL: FRAUD_URL,
        E2E_MODULAR_OUTPUT_DIR: path.join(tempDir, "test-results"),
      },
    },
  );
  exitCode = pw.status ?? 1;
} finally {
  for (const child of children) killTree(child);
  await sleep(300);
  try {
    fs.rmSync(tempDir, { recursive: true, force: true });
  } catch {
    // Best-effort temp cleanup on Windows file locks.
  }
}

process.exit(exitCode);
