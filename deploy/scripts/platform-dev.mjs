#!/usr/bin/env node
/** Local Core Spine, IDP Worker, Fraud Shield and Web platform on Docker Compose. */
import { spawn } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import { parseArgs } from "node:util";
import {
  copyIfMissing,
  findExecutable,
  llamaServe,
  parseEnvFile,
  resolveExecutable,
  ROOT,
  run,
} from "./runtime-env.mjs";

const { values: flags, positionals } = parseArgs({
  args: process.argv.slice(2).filter((arg) => arg !== "--"),
  allowPositionals: true,
  options: {
    help: { type: "boolean", short: "h" },
    "no-nuextract": { type: "boolean" },
    "platform-only": { type: "boolean" },
    "no-build": { type: "boolean" },
    "no-pull": { type: "boolean" },
    "no-follow": { type: "boolean" },
  },
});

const command = flags.help ? "help" : (positionals[0] ?? "up");
const modules = ["idp", "fraud"];
const requested = (process.env.COMPOSE_PROFILES ?? "idp,fraud")
  .split(",")
  .map((name) => name.trim())
  .filter(Boolean);
const enabled = modules.filter((name) => requested.includes(name));
const project = process.env.COMPOSE_PROJECT_NAME || "repody-local";
const localEnvName = ".env.platform.local";
const envFile = path.resolve(ROOT, process.env.REPODY_LOCAL_ENV_FILE || localEnvName);
const llamaPaths = path.join(ROOT, "deploy/llamacpp/paths.local.env");
const dev = command === "dev";

function help() {
  console.log(`
Repody local platform (Windows and Linux)

  bun run platform setup      Create local credentials and build images
  bun run platform            Start Core, the selected workers, and the web app
  bun run platform dev        Run Core with source reload and Next.js on the host
  bun run platform status     Show Compose service state
  bun run platform logs       Follow container logs (use --no-follow for a snapshot)
  bun run platform stop       Stop the platform and its optional host model
  bun run platform doctor     Check the tools and model configuration
  bun run platform bootstrap  Set up and start the platform

COMPOSE_PROFILES=idp or COMPOSE_PROFILES=fraud selects one module.
The default starts both. --platform-only and --no-nuextract skip llama-server.
--no-build uses existing images. REPODY_IMAGE_REGISTRY and REPODY_IMAGE_TAG select
published images. --no-pull uses the published images already loaded.

Guide: docs/LOCAL.md`);
}

function fail(message) {
  console.error(message);
  process.exit(1);
}

if (command === "help") {
  help();
  process.exit(0);
}
if (!enabled.length || requested.some((name) => ![...modules, "oidc"].includes(name))) {
  fail("Set COMPOSE_PROFILES to idp, fraud, or idp,fraud.");
}

function parsePort(raw, fallback) {
  const parsed = Number.parseInt(String(raw ?? ""), 10);
  return Number.isInteger(parsed) && parsed > 0 && parsed <= 65535 ? parsed : fallback;
}

const settings = { ...parseEnvFile(envFile), ...process.env };
const model = { ...parseEnvFile(llamaPaths), ...process.env };
const webPort = parsePort(settings.WEB_PORT, 3000);
const corePort = parsePort(settings.CORE_PORT, 8000);
const keycloakPort = parsePort(settings.KEYCLOAK_PORT, 8080);
const hatchetPort = parsePort(settings.HATCHET_DASHBOARD_PORT, 8888);
const webUrl = `http://localhost:${webPort}`;
const issuer = `http://localhost:${keycloakPort}/realms/repody`;
const repository = settings.REPODY_IMAGE_REGISTRY?.replace(/\/$/, "") || "";
const imagePrefix = repository ? `${repository}/` : "";
const tag = settings.REPODY_IMAGE_TAG || "dev";
const modelUrl = settings.IDP_INFERENCE_BASE_URL;
const withHostModel =
  enabled.includes("idp") && !modelUrl && !flags["no-nuextract"] && !flags["platform-only"];
const images = ["core", "web", "keycloak", ...enabled];

const composeEnv = {
  ...Object.fromEntries(
    images.map((name) => [
      `REPODY_${name.toUpperCase()}_IMAGE`,
      `${imagePrefix}repody-${name}:${tag}`,
    ]),
  ),
  COMPOSE_PROFILES: [...enabled, "oidc"].join(","),
  DEPLOYMENT_ENVIRONMENT: "development",
  OIDC_ENABLED: "true",
  TENANCY: settings.TENANCY || "single",
  REPODY_ENABLED_MODULES: enabled.join(","),
  REPODY_PULL_POLICY: repository && !flags["no-pull"] ? "missing" : "never",
  WEB_BIND: "127.0.0.1",
  BETTER_AUTH_URL: webUrl,
  KEYCLOAK_HOSTNAME: `http://localhost:${keycloakPort}`,
  OIDC_ISSUER: issuer,
  IDP_INFERENCE_BASE_URL:
    modelUrl || `http://host.docker.internal:${model.LLAMACPP_PORT || 8081}/v1`,
  IDP_INFERENCE_MODEL:
    settings.IDP_INFERENCE_MODEL || model.LLAMACPP_MODEL_ALIAS || "nuextract3-q8_0",
};

function compose(...args) {
  run(
    "docker",
    [
      "compose",
      "--project-name",
      project,
      "--env-file",
      envFile,
      "-f",
      "deploy/compose.modules.yaml",
      "-f",
      "deploy/compose.local.yaml",
      ...(dev ? ["-f", "deploy/compose.local-dev.yaml"] : []),
      ...args,
    ],
    { inherit: true, env: composeEnv },
  );
}

function ensureEnv() {
  if (fs.existsSync(envFile)) return;
  const directory = fs.mkdtempSync(path.join(path.dirname(envFile), ".env.platform.tmp-"));
  const generated = path.join(directory, localEnvName);
  try {
    const result = run(
      resolveExecutable("uv"),
      [
        "run",
        "--locked",
        "--project",
        ROOT,
        "python",
        path.join(ROOT, "deploy/scripts/local-platform-env.py"),
      ],
      { cwd: directory, inherit: true, allowFail: true },
    );
    if (result.status !== 0) throw new Error("Could not generate local Compose credentials.");
    try {
      fs.linkSync(generated, envFile);
    } catch (error) {
      if (error.code !== "EEXIST" || !fs.statSync(envFile, { throwIfNoEntry: false })?.isFile()) {
        throw error;
      }
      return;
    }
  } finally {
    fs.rmSync(generated, { force: true });
    fs.rmdirSync(directory);
  }
  console.log(`Created ${path.relative(ROOT, envFile)}`);
}

function checkTools() {
  run(process.execPath, ["scripts/check-toolchain.mjs"], { inherit: true });
  run("docker", ["info", "--format", "Docker {{.ServerVersion}}"], { inherit: true });
  run("docker", ["compose", "version"], { inherit: true });
  if (!fs.existsSync(envFile) && !findExecutable("uv")) {
    fail("Install uv to initialize local credentials.");
  }
}

function buildImages() {
  if (flags["no-build"]) return;
  if (repository) {
    if (command === "setup" && !flags["no-pull"]) compose("pull", "--policy", "missing");
    return;
  }
  const singleModuleTargets = { idp: "idp-only", fraud: "fraud-only" };
  const target = enabled.length === 2 ? "platform" : singleModuleTargets[enabled[0]];
  const env = {
    REPODY_IMAGE_REGISTRY: "",
    REPODY_IMAGE_TAG: tag,
    ...Object.fromEntries(images.map((name) => [`REPODY_${name.toUpperCase()}_IMAGE_TAG`, tag])),
  };
  run("docker", ["buildx", "bake", "-f", "docker-bake.hcl", target, "--load"], {
    inherit: true,
    env,
  });
}

function checkModel() {
  if (!withHostModel) return;
  if (!(model.LLAMACPP_EXE || findExecutable("llama-server"))) {
    fail("Install llama-server or set LLAMACPP_EXE.");
  }
  if (
    !model.LLAMACPP_HF &&
    ![model.LLAMACPP_MODEL, model.LLAMACPP_MMPROJ].every((file) => file && fs.existsSync(file))
  ) {
    fail(
      "Set LLAMACPP_MODEL and LLAMACPP_MMPROJ in deploy/llamacpp/paths.local.env, or use --no-nuextract.",
    );
  }
}

function prepare() {
  checkTools();
  ensureEnv();
  if (enabled.includes("idp") && (command === "setup" || withHostModel)) {
    copyIfMissing(path.join(ROOT, "deploy/llamacpp/paths.local.env.example"), llamaPaths);
  }
}

function setup() {
  prepare();
  buildImages();
}

function startContainers() {
  checkModel();
  setup();
  if (withHostModel) llamaServe("serve");
  compose("up", "-d", "--wait", "--wait-timeout", "300", "--remove-orphans");
}

function printReady() {
  console.log(`
Repody local platform is ready:
  UI       http://localhost:${webPort}
  Core API http://localhost:${corePort}/v1/healthz
  Keycloak http://localhost:${keycloakPort}
  Hatchet  http://localhost:${hatchetPort}
  Sign-in  operator@repody.local / repody-dev
           (manager@repody.local publishes workflows, admin@repody.local is platform admin)

  bun run platform status | logs | stop
`);
}

function up() {
  startContainers();
  printReady();
}

function runDev() {
  startContainers();
  const resolved = { ...parseEnvFile(envFile), ...process.env };
  const nextEnv = {
    ...process.env,
    PORT: String(webPort),
    BETTER_AUTH_URL: webUrl,
    BETTER_AUTH_SECRET: resolved.AUTH_SECRET,
    REPODY_OIDC_ENABLED: "true",
    AUTH_KEYCLOAK_ID: "repody-web",
    AUTH_KEYCLOAK_SECRET: resolved.AUTH_KEYCLOAK_CLIENT_SECRET,
    AUTH_KEYCLOAK_ISSUER: issuer,
    AUTH_KEYCLOAK_INTERNAL_ISSUER: issuer,
    REPODY_ENABLED_MODULES: enabled.join(","),
    INTERNAL_CORE_API_URL: `http://127.0.0.1:${corePort}`,
  };
  console.log(`
  UI (host dev)  http://localhost:${webPort}
  Core API       http://localhost:${corePort}/v1/healthz (source reload)
  Ctrl+C stops Next.js; \`bun run platform stop\` stops containers.
`);
  const child = spawn(
    process.execPath,
    [path.join(ROOT, "node_modules/next/dist/bin/next"), "dev", "--port", String(webPort)],
    { cwd: ROOT, stdio: "inherit", env: nextEnv },
  );
  const forward = (signal) => child.kill(signal);
  process.on("SIGINT", () => forward("SIGINT"));
  process.on("SIGTERM", () => forward("SIGTERM"));
  child.on("exit", (code) => process.exit(code ?? 0));
}

const commands = {
  setup,
  bootstrap: up,
  up,
  dev: runDev,
  doctor() {
    checkTools();
    checkModel();
    console.log(
      `ok: tools ready (modules=${enabled.join(",")}, model=${withHostModel ? "host llama-server" : "skipped"})`,
    );
  },
  status: () => compose("--profile", "*", "ps", "--all"),
  logs: () =>
    compose("--profile", "*", "logs", "--tail", "200", ...(flags["no-follow"] ? [] : ["--follow"])),
  stop() {
    if (withHostModel) llamaServe("stop", { allowFail: true });
    compose("--profile", "*", "down", "--remove-orphans");
  },
};

if (!Object.hasOwn(commands, command) || positionals.length > 1) {
  fail("Run bun run platform help for supported commands.");
}
if (["status", "logs", "stop"].includes(command) && !fs.existsSync(envFile)) {
  fail("Local platform credentials are missing. Run bun run platform setup.");
}
commands[command]();
