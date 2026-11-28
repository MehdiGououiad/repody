#!/usr/bin/env node
/**
 * Deploy assets check with the standard tools:
 *   helm lint, helm template | kubeconform (Kubernetes schemas across IDP-only, Fraud-only,
 *   and full platform profiles), kubectl kustomize, docker buildx bake --print (bake variable
 *   validation), docker compose config for the VPS stack and modular profiles, the deploy's own
 *   gate on the VPS stack (deploy/vps/check_compose.py), the docs link check, and that backup.sh
 *   restores into the stack's own Postgres image.
 *
 * kubeconform runs from its official image when the binary is not installed.
 */
import { spawnSync } from "node:child_process";
import { existsSync, readFileSync } from "node:fs";

const CHART = "deploy/helm/repody";
const PRODUCTION_VALUES = `${CHART}/values-production.yaml.example`;
const MODULES_COMPOSE = "deploy/compose.modules.yaml";

function run(cmd, args, input, env) {
  return spawnSync(cmd, args, {
    encoding: "utf8",
    input,
    env: env ? { ...process.env, ...env } : process.env,
    maxBuffer: 64 * 1024 * 1024,
  });
}

/** deploy/vps/env.example as variables, blanks filled, so `${VAR:?}` can resolve. */
function stackEnv() {
  const entries = readFileSync("deploy/vps/env.example", "utf8")
    .split(/\r?\n/)
    .filter((line) => /^[A-Z][A-Z0-9_]*=/.test(line))
    .map((line) => line.split(/=(.*)/s, 2))
    .map(([key, value]) => [key, value || "deploy-check"]);
  // Each deploy writes REPODY_VERSION to release.env beside .env.
  return { ...Object.fromEntries(entries), REPODY_VERSION: "0.0.0" };
}

function kubeconform(manifests) {
  const args = ["-strict", "-summary", "-"];
  const local = run("kubeconform", ["-v"]);
  return local.status === 0
    ? run("kubeconform", args, manifests)
    : run("docker", ["run", "--rm", "-i", "ghcr.io/yannh/kubeconform:v0.7.0", ...args], manifests);
}

/** Render Helm chart, validate with kubeconform, and assert required/forbidden patterns. */
function helmKubeconform(helmArgs, { mustInclude = [], mustExclude = [] } = {}) {
  const rendered = run("helm", ["template", "repody", CHART, ...helmArgs]);
  if (rendered.status !== 0) {
    return rendered;
  }
  const checked = kubeconform(rendered.stdout);
  if (checked.status !== 0) {
    return checked;
  }
  const matches = (pattern) =>
    pattern instanceof RegExp ? pattern.test(rendered.stdout) : rendered.stdout.includes(pattern);
  for (const needle of mustInclude) {
    if (!matches(needle)) {
      return {
        status: 1,
        stderr: `rendered Helm manifests missing expected pattern: ${needle}`,
      };
    }
  }
  for (const needle of mustExclude) {
    if (matches(needle)) {
      return {
        status: 1,
        stderr: `rendered Helm manifests unexpectedly matched: ${needle}`,
      };
    }
  }
  return checked;
}

/** Validate that Helm refuses a release with zero product modules enabled. */
function helmRefusesNoModules() {
  const result = run("helm", [
    "template",
    "repody",
    CHART,
    "--set",
    "modules.idp.enabled=false",
    "--set",
    "modules.fraud.enabled=false",
  ]);
  return result.status !== 0 && result.stderr.includes("at least one product module")
    ? { status: 0 }
    : {
        status: 1,
        stderr: `helm template unexpectedly allowed zero enabled product modules:\n${result.stderr}`,
      };
}

/** Synthetic non-secret env so `${VAR:?}` resolves when validating `deploy/compose.modules.yaml`. */
function modulesEnv() {
  return {
    POSTGRES_PASSWORD: "deploy-check",
    REPODY_CORE_DB_PASSWORD: "deploy-check",
    REPODY_IDP_DB_PASSWORD: "deploy-check",
    REPODY_FRAUD_DB_PASSWORD: "deploy-check",
    HATCHET_DB_PASSWORD: "deploy-check",
    KEYCLOAK_DB_PASSWORD: "deploy-check",
    HATCHET_ADMIN_PASSWORD: "deploy-check",
    KEYCLOAK_BOOTSTRAP_PASSWORD: "deploy-check",
    AUTH_SECRET: "deploy-check",
    AUTH_KEYCLOAK_CLIENT_SECRET: "deploy-check",
    S3_SECRET_KEY: "deploy-check",
  };
}

/** Validate a modular Compose profile config and assert required/forbidden service names. */
function modulesComposeCheck(profiles, { mustInclude = [], mustExclude = [] } = {}) {
  const profileArgs = profiles.flatMap((profile) => ["--profile", profile]);
  const env = modulesEnv();
  const valid = run(
    "docker",
    ["compose", "-f", MODULES_COMPOSE, ...profileArgs, "config", "-q"],
    undefined,
    env,
  );
  if (valid.status !== 0) {
    return valid;
  }
  const list = run(
    "docker",
    ["compose", "-f", MODULES_COMPOSE, ...profileArgs, "config", "--services"],
    undefined,
    env,
  );
  if (list.status !== 0) {
    return list;
  }
  const services = new Set(
    list.stdout
      .split(/\r?\n/)
      .map((line) => line.trim())
      .filter(Boolean),
  );
  for (const svc of mustInclude) {
    if (!services.has(svc)) {
      return {
        status: 1,
        stderr: `${MODULES_COMPOSE} (${profiles.join(",")}) missing expected service: ${svc}`,
      };
    }
  }
  for (const svc of mustExclude) {
    if (services.has(svc)) {
      return {
        status: 1,
        stderr: `${MODULES_COMPOSE} (${profiles.join(",")}) unexpectedly included service: ${svc}`,
      };
    }
  }
  return { status: 0 };
}

const PYTHON = process.platform === "win32" ? "python" : "python3";

/** The stack as the deploy renders it, through the gate deploy.yml runs before starting it. */
function stackGate() {
  const config = run(
    "docker",
    ["compose", "-f", "deploy/vps/compose.yaml", "config", "--format", "json"],
    undefined,
    stackEnv(),
  );
  return config.status === 0 ? run(PYTHON, ["deploy/vps/check_compose.py"], config.stdout) : config;
}

/** The gate itself refuses a stack that reaches outside (a privileged service, the host's paths). */
function gateRefuses() {
  const escaping = JSON.stringify({
    services: {
      web: { privileged: true, volumes: [{ type: "bind", source: "/var/run/docker.sock" }] },
    },
  });
  const result = run(PYTHON, ["deploy/vps/check_compose.py"], escaping);
  return result.status === 1 && result.stderr.includes("docker.sock")
    ? { status: 0 }
    : {
        status: 1,
        stderr: `check_compose.py let an escaping stack through:
${result.stderr}`,
      };
}

const steps = [
  ["helm lint", () => run("helm", ["lint", CHART, "-f", PRODUCTION_VALUES])],
  [
    "helm template | kubeconform (defaults)",
    () =>
      helmKubeconform([], {
        mustInclude: [/\bname: repody-api\b/],
        mustExclude: [/\bname: repody-fraud\b/, /\bname: repody-core\b/],
      }),
  ],
  [
    "helm template | kubeconform (production example)",
    () => helmKubeconform(["-f", PRODUCTION_VALUES], { mustInclude: [/\bname: repody-api\b/] }),
  ],
  [
    "helm template | kubeconform (fraud-only)",
    () =>
      helmKubeconform(
        [
          "--set",
          "modules.idp.enabled=false",
          "--set",
          "modules.fraud.enabled=true",
          "--set",
          "modules.core.enabled=true",
        ],
        {
          mustInclude: [
            /\bname: repody-fraud\b/,
            /\bname: repody-fraud-worker\b/,
            /\bname: repody-core\b/,
            'REPODY_ENABLED_MODULES: "fraud"',
            "INTERNAL_CORE_API_URL",
            "INTERNAL_FRAUD_API_URL",
          ],
          mustExclude: [
            /\bname: repody-api\b/,
            /\bname: repody-worker\b/,
            /\bname: repody-migrations\b/,
            /app\.kubernetes\.io\/component: api\b/,
            "http://repody-api:8000",
            "INTERNAL_API_URL",
          ],
        },
      ),
  ],
  [
    "helm template | kubeconform (full platform: idp+fraud)",
    () =>
      helmKubeconform(
        [
          "--set",
          "modules.idp.enabled=true",
          "--set",
          "modules.fraud.enabled=true",
          "--set",
          "modules.core.enabled=true",
          "--set",
          "core.worker.enabled=true",
          "--set",
          "fraud.gpuWorkers.enabled=true",
          "--set",
          "networkPolicy.enabled=true",
        ],
        {
          mustInclude: [
            /\bname: repody-api\b/,
            /\bname: repody-core\b/,
            /\bname: repody-core-worker\b/,
            /\bname: repody-fraud\b/,
            /\bname: repody-fraud-worker\b/,
            /\bname: repody-fraud-gpu-worker\b/,
            'REPODY_ENABLED_MODULES: "idp,fraud"',
            "INTERNAL_API_URL",
            "INTERNAL_CORE_API_URL",
            "INTERNAL_FRAUD_API_URL",
          ],
        },
      ),
  ],
  ["helm template rejects zero enabled product modules", helmRefusesNoModules],
  ["kustomize CloudNativePG", () => run("kubectl", ["kustomize", "deploy/managed/cloudnativepg"])],
  ["bake --print", () => run("docker", ["buildx", "bake", "-f", "docker-bake.hcl", "--print"])],
  [
    "compose config (VPS stack)",
    () =>
      run(
        "docker",
        ["compose", "-f", "deploy/vps/compose.yaml", "config", "-q"],
        undefined,
        stackEnv(),
      ),
  ],
  ["the deploy's gate passes the VPS stack (check_compose.py)", stackGate],
  ["the deploy's gate refuses an escaping stack", gateRefuses],
  ["docs links and commands", () => run("node", ["deploy/scripts/check-command-docs.mjs"])],
  ["backup restore test uses the stack's Postgres", samePostgres],
];

if (existsSync(MODULES_COMPOSE)) {
  steps.push(
    [
      "compose config (modules: fraud-only)",
      () =>
        modulesComposeCheck(["fraud"], {
          mustInclude: ["core-api", "fraud-api", "fraud-worker", "web"],
          mustExclude: ["idp-api", "idp-worker", "idp-migrate"],
        }),
    ],
    [
      "compose config (modules: idp-only)",
      () =>
        modulesComposeCheck(["idp"], {
          mustInclude: ["core-api", "idp-api", "idp-worker", "web"],
          mustExclude: ["fraud-api", "fraud-worker", "fraud-migrate"],
        }),
    ],
    [
      "compose config (modules: full platform)",
      () =>
        modulesComposeCheck(["idp", "fraud"], {
          mustInclude: ["core-api", "idp-api", "fraud-api", "web"],
        }),
    ],
  );
}

/** Dependabot updates compose.yaml, not the image pinned in backup.sh: they must not drift. */
function samePostgres() {
  const stack = readFileSync("deploy/vps/compose.yaml", "utf8").match(/image: (postgres:\S+)/)?.[1];
  const backup = readFileSync("deploy/vps/backup.sh", "utf8").match(
    /POSTGRES_IMAGE="([^"]+)"/,
  )?.[1];
  return stack && stack === backup
    ? { status: 0 }
    : { status: 1, stderr: `compose.yaml runs ${stack}, backup.sh restores into ${backup}` };
}

let failed = false;
for (const [label, check] of steps) {
  const result = check();
  if (result.status === 0) {
    console.error(`ok: ${label}`);
    continue;
  }
  failed = true;
  console.error(`failed: ${label}\n${`${result.stdout ?? ""}${result.stderr ?? ""}`.trimEnd()}`);
}
process.exit(failed ? 1 : 0);
