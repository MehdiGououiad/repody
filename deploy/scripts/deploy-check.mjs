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
  if (local.status === 0) {
    return run("kubeconform", args, manifests);
  }
  const dockerArgs = ["run", "--rm", "-i", "ghcr.io/yannh/kubeconform:v0.7.0", ...args];
  let result = run("docker", dockerArgs, manifests);
  for (let attempt = 1; attempt < 3 && result.status !== 0; attempt += 1) {
    result = run("docker", dockerArgs, manifests);
  }
  return result;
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

/** Validate that Helm refuses an invalid or disallowed configuration. */
function helmRefuses(args, expectedError, failureLabel) {
  const result = run("helm", ["template", "repody", CHART, ...args]);
  return result.status !== 0 && result.stderr.includes(expectedError)
    ? { status: 0 }
    : {
        status: 1,
        stderr: `${failureLabel}:\n${result.stderr}`,
      };
}

/** Synthetic non-secret env so `${VAR:?}` resolves when validating the modular manifests. */
function modulesEnv(files) {
  const raw = files.map((file) => readFileSync(file, "utf8")).join("\n");
  const keys = new Set(Array.from(raw.matchAll(/\$\{([A-Z][A-Z0-9_]*):\?/g), (match) => match[1]));
  return Object.fromEntries([...keys].map((key) => [key, "deploy-check"]));
}

/** Validate a modular Compose profile config and assert required/forbidden service names. */
function modulesComposeCheck(profiles, { files = [], mustInclude = [], mustExclude = [] } = {}) {
  const manifests = [MODULES_COMPOSE, ...files];
  const args = [
    "compose",
    ...manifests.flatMap((file) => ["-f", file]),
    ...profiles.flatMap((profile) => ["--profile", profile]),
    "config",
  ];
  const env = modulesEnv(manifests);
  const valid = run("docker", [...args, "-q"], undefined, env);
  if (valid.status !== 0) {
    return valid;
  }
  const list = run("docker", [...args, "--services"], undefined, env);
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
        stderr: `${manifests.join(", ")} (${profiles.join(",")}) missing expected service: ${svc}`,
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
function stackGate(extraFiles = [], gateArgs = []) {
  const files = ["deploy/vps/compose.yaml", ...extraFiles];
  const config = run(
    "docker",
    ["compose", ...files.flatMap((file) => ["-f", file]), "config", "--format", "json"],
    undefined,
    stackEnv(),
  );
  return config.status === 0
    ? run(PYTHON, ["deploy/vps/check_compose.py", ...gateArgs], config.stdout)
    : config;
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
            /\bname: repody-fraud-worker\b/,
            /\bname: repody-core\b/,
            'REPODY_ENABLED_MODULES: "fraud"',
            "INTERNAL_CORE_API_URL",
          ],
          mustExclude: [
            /\bname: repody-fraud$/m,
            /\bname: repody-api\b/,
            /\bname: repody-worker\b/,
            /\bname: repody-migrations\b/,
            /app\.kubernetes\.io\/component: api\b/,
            /repody-api:8000/,
            "INTERNAL_API_URL",
            "INTERNAL_FRAUD_API_URL",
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
          "networkPolicy.enabled=true",
        ],
        {
          mustInclude: [
            /\bname: repody-api\b/,
            /\bname: repody-core\b/,
            /\bname: repody-core-worker\b/,
            /\bname: repody-fraud-worker\b/,
            'REPODY_ENABLED_MODULES: "idp,fraud"',
            "INTERNAL_API_URL",
            "INTERNAL_CORE_API_URL",
          ],
          mustExclude: [/\bname: repody-fraud$/m, "INTERNAL_FRAUD_API_URL"],
        },
      ),
  ],
  [
    "helm template rejects zero enabled product modules",
    () =>
      helmRefuses(
        ["--set", "modules.idp.enabled=false", "--set", "modules.fraud.enabled=false"],
        "at least one product module",
        "helm template unexpectedly allowed zero enabled product modules",
      ),
  ],
  [
    "helm template rejects deprecated AUDIT_REQUIRE_CLIENT_GROUP",
    () =>
      helmRefuses(
        ["--set", "config.AUDIT_REQUIRE_CLIENT_GROUP=false"],
        "AUDIT_REQUIRE_CLIENT_GROUP was replaced by config.AUDIT_TENANCY",
        "helm template unexpectedly allowed deprecated AUDIT_REQUIRE_CLIENT_GROUP",
      ),
  ],
  [
    "helm template rejects invalid AUDIT_TENANCY",
    () =>
      helmRefuses(
        ["--set", "config.AUDIT_TENANCY=both"],
        "config.AUDIT_TENANCY must be shared or single",
        "helm template unexpectedly allowed invalid AUDIT_TENANCY",
      ),
  ],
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
  [
    "VPS modular staging Compose isolation",
    () => stackGate(["deploy/vps/compose.modular-staging.yaml"], ["--core-only"]),
  ],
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
          mustInclude: ["core-api", "fraud-worker", "web"],
          mustExclude: ["fraud-api", "idp-api", "idp-worker", "idp-migrate"],
        }),
    ],
    [
      "compose config (modules: idp-only)",
      () =>
        modulesComposeCheck(["idp"], {
          mustInclude: ["core-api", "idp-worker", "web"],
          mustExclude: ["idp-api", "idp-migrate", "fraud-api", "fraud-worker", "fraud-migrate"],
        }),
    ],
    [
      "compose config (modules: full platform)",
      () =>
        modulesComposeCheck(["idp", "fraud"], {
          mustInclude: ["core-api", "idp-worker", "fraud-worker", "web"],
          mustExclude: ["idp-api", "idp-migrate", "fraud-api"],
        }),
    ],
    [
      "compose config (local source reload)",
      () =>
        modulesComposeCheck(["idp", "fraud", "oidc"], {
          files: ["deploy/compose.local.yaml", "deploy/compose.local-dev.yaml"],
          mustInclude: ["core-api", "core-worker", "idp-worker", "fraud-worker", "keycloak"],
          mustExclude: ["api", "worker", "web"],
        }),
    ],
  );
}

/** Dependabot updates compose files, not the images pinned in backup.sh: they must not drift. */
function samePostgres() {
  const backupScript = readFileSync("deploy/vps/backup.sh", "utf8");
  const images = [
    ["deploy/vps/compose.yaml", /image: (postgres:\S+)/, /^POSTGRES_IMAGE="([^"]+)"/m],
    [
      "deploy/vps/compose.modular-staging.yaml",
      /image: (pgvector\/pgvector:\S+)/,
      /^MODULE_POSTGRES_IMAGE="([^"]+)"/m,
    ],
    [
      "deploy/compose.modules.yaml",
      /image: (pgvector\/pgvector:\S+)/,
      /^MODULE_POSTGRES_IMAGE="([^"]+)"/m,
    ],
    // The restore test serves the restored documents with the stack's SeaweedFS.
    ["deploy/vps/compose.yaml", /image: (chrislusf\/seaweedfs:\S+)/, /^SEAWEEDFS_IMAGE="([^"]+)"/m],
  ];
  for (const [file, stackPattern, backupPattern] of images) {
    const stack = readFileSync(file, "utf8").match(stackPattern)?.[1];
    const backup = backupScript.match(backupPattern)?.[1];
    if (!stack || stack !== backup) {
      return { status: 1, stderr: `${file} runs ${stack}, backup.sh restores into ${backup}` };
    }
  }
  return { status: 0 };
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
