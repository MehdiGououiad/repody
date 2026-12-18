#!/usr/bin/env node
/**
 * Deploy assets check with the standard tools:
 *   helm lint, helm template | kubeconform (Kubernetes schemas across default, production,
 *   IDP-only, and Fraud-only profiles), kubectl kustomize, docker buildx bake --print,
 *   docker compose config for the single-Postgres VPS stack and modular Compose profiles,
 *   deploy/vps/check_compose.py isolation gate, docs command hygiene, and image pin alignment
 *   between Compose and backup.sh.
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
  return { ...Object.fromEntries(entries), REPODY_VERSION: "0.0.0" };
}

function kubeconform(manifests) {
  const args = ["-strict", "-summary", "-"];
  const local = run("kubeconform", ["-v"]);
  if (local.status === 0) {
    return run("kubeconform", args, manifests);
  }
  const dockerArgs = [
    "run",
    "--rm",
    "-i",
    "ghcr.io/yannh/kubeconform:v0.7.0@sha256:85dbef6b4b312b99133decc9c6fc9495e9fc5f92293d4ff3b7e1b30f5611823c",
    ...args,
  ];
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

/**
 * With NetworkPolicy on, only Core pods may reach Postgres (:5432), and in-cluster services are
 * reachable by namespace (an ipBlock does not reliably match pod IPs).
 */
function networkPolicyKeepsPostgresToCore() {
  const rendered = run("helm", [
    "template",
    "repody",
    CHART,
    "--set",
    "networkPolicy.enabled=true",
    "--set",
    "networkPolicy.egressCidrs={10.0.0.0/8}",
    "--set",
    "networkPolicy.egressNamespaces[0].namespace=keycloak",
    "--set",
    "networkPolicy.egressNamespaces[0].ports={8080,5432}",
    "--set",
    "networkPolicy.databaseNamespaces={repody-data}",
  ]);
  if (rendered.status !== 0) return rendered;
  const policies = rendered.stdout
    .split(/^---$/m)
    .filter((doc) => /^kind: NetworkPolicy$/m.test(doc));
  const named = (name) => policies.find((doc) => new RegExp(`^  name: ${name}$`, "m").test(doc));
  const shared = named("repody");
  const db = named("repody-core-db-egress");
  const problems = [];
  if (!shared) problems.push("the shared NetworkPolicy is missing");
  else {
    if (/port: 5432\b/.test(shared)) problems.push("the shared policy lets every pod reach :5432");
    if (!/kubernetes\.io\/metadata\.name: "keycloak"/.test(shared))
      problems.push("egressNamespaces did not render");
  }
  if (!db) problems.push("the Core-only database policy is missing");
  else if (!/kubernetes\.io\/metadata\.name: "repody-data"/.test(db))
    problems.push("databaseNamespaces did not render");
  return problems.length
    ? { status: 1, stderr: problems.join("\n") }
    : kubeconform(rendered.stdout);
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

/** Synthetic non-secret env so `${VAR:?}` resolves when validating `deploy/compose.modules.yaml`. */
function modulesEnv() {
  const raw = readFileSync(MODULES_COMPOSE, "utf8");
  const keys = new Set(Array.from(raw.matchAll(/\$\{([A-Z][A-Z0-9_]*):\?/g), (match) => match[1]));
  return Object.fromEntries([...keys].map((key) => [key, "deploy-check"]));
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

const EXPECTED_PROFILED_SERVICES = "alloy,loki,grafana,bugsink,bugsink-init,bugsink-project";

/** The stack as the deploy renders it, through the gate deploy.yml runs before starting it. */
function stackGate() {
  const config = run(
    "docker",
    ["compose", "--profile", "*", "-f", "deploy/vps/compose.yaml", "config", "--format", "json"],
    undefined,
    stackEnv(),
  );
  return config.status === 0
    ? run(
        PYTHON,
        ["deploy/vps/check_compose.py", "--expect-services", EXPECTED_PROFILED_SERVICES],
        config.stdout,
      )
    : config;
}

/** The gate itself refuses a stack that reaches outside (a privileged service, host paths, public ports, missing hardening or missing profiled services). */
function gateRefuses() {
  const escaping = JSON.stringify({
    services: {
      web: {
        privileged: true,
        ports: [{ published: "3000", target: 3000 }],
        volumes: [{ type: "bind", source: "/var/run/docker.sock" }],
      },
      alloy: {
        security_opt: ["no-new-privileges:true"],
        volumes: [{ type: "bind", source: "/etc/shadow", target: "/etc/shadow", read_only: true }],
      },
      loki: {
        read_only: true,
        security_opt: ["no-new-privileges:true"],
        configs: [{ source: "loki", target: "/etc/loki/config.yaml" }],
      },
    },
    configs: { loki: { name: "repody_loki", content: "auth_enabled: false" } },
  });
  const result = run(
    PYTHON,
    ["deploy/vps/check_compose.py", "--expect-services", "alloy,grafana"],
    escaping,
  );
  const ok =
    result.status === 1 &&
    result.stderr.includes("docker.sock") &&
    result.stderr.includes("alloy: mounts the host path /etc/shadow") &&
    result.stderr.includes("expected service grafana missing") &&
    result.stderr.includes("no-new-privileges:true") &&
    result.stderr.includes("non-loopback") &&
    result.stderr.includes("inline config loki");
  return ok
    ? { status: 0 }
    : {
        status: 1,
        stderr: `check_compose.py let an escaping stack through:\n${result.stderr}`,
      };
}

const steps = [
  ["helm lint", () => run("helm", ["lint", CHART, "-f", PRODUCTION_VALUES])],
  [
    "helm template | kubeconform (defaults: full platform)",
    () =>
      helmKubeconform([], {
        mustInclude: [
          /\bname: repody-core\b/,
          /\bname: repody-core-worker\b/,
          /\bname: repody-idp-worker\b/,
          /\bname: repody-fraud-worker\b/,
          'REPODY_ENABLED_MODULES: "idp,fraud"',
          "INTERNAL_CORE_API_URL",
        ],
        mustExclude: [
          /\bname: repody-api\b/,
          /\bname: repody-migrations\b/,
          "INTERNAL_API_URL",
          "AUDIT_DATABASE_URL",
          "repody-backend",
        ],
      }),
  ],
  [
    "NetworkPolicy: Postgres only from Core, in-cluster services by namespace",
    networkPolicyKeepsPostgresToCore,
  ],
  [
    "helm template | kubeconform (production example)",
    () =>
      helmKubeconform(["-f", PRODUCTION_VALUES], {
        mustInclude: [
          /\bname: repody-core\b/,
          /\bname: repody-core-worker\b/,
          /\bname: repody-idp-worker\b/,
          /\bname: repody-fraud-worker\b/,
        ],
        mustExclude: [/\bname: repody-api\b/, "INTERNAL_API_URL", "AUDIT_DATABASE_URL"],
      }),
  ],
  [
    "helm template | kubeconform (fraud-only)",
    () =>
      helmKubeconform(
        ["--set", "modules.idp.enabled=false", "--set", "modules.fraud.enabled=true"],
        {
          mustInclude: [
            /\bname: repody-core\b/,
            /\bname: repody-core-worker\b/,
            /\bname: repody-fraud-worker\b/,
            'REPODY_ENABLED_MODULES: "fraud"',
            "INTERNAL_CORE_API_URL",
          ],
          mustExclude: [
            /\bname: repody-idp-worker\b/,
            /\bname: repody-api\b/,
            /\bname: repody-migrations\b/,
            "INTERNAL_API_URL",
            "AUDIT_DATABASE_URL",
          ],
        },
      ),
  ],
  [
    "helm template | kubeconform (idp-only)",
    () =>
      helmKubeconform(
        ["--set", "modules.idp.enabled=true", "--set", "modules.fraud.enabled=false"],
        {
          mustInclude: [
            /\bname: repody-core\b/,
            /\bname: repody-core-worker\b/,
            /\bname: repody-idp-worker\b/,
            'REPODY_ENABLED_MODULES: "idp"',
            "INTERNAL_CORE_API_URL",
          ],
          mustExclude: [
            /\bname: repody-fraud-worker\b/,
            /\bname: repody-api\b/,
            "INTERNAL_API_URL",
            "AUDIT_DATABASE_URL",
          ],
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
    "helm template rejects invalid REPODY_TENANCY",
    () =>
      helmRefuses(
        ["--set", "config.REPODY_TENANCY=both"],
        "config.REPODY_TENANCY must be shared or single",
        "helm template unexpectedly allowed invalid REPODY_TENANCY",
      ),
  ],
  ["kustomize CloudNativePG", () => run("kubectl", ["kustomize", "deploy/managed/cloudnativepg"])],
  ["bake --print", () => run("docker", ["buildx", "bake", "-f", "docker-bake.hcl", "--print"])],
  [
    "compose config (VPS stack, all profiles)",
    () =>
      run(
        "docker",
        ["compose", "--profile", "*", "-f", "deploy/vps/compose.yaml", "config", "-q"],
        undefined,
        stackEnv(),
      ),
  ],
  ["the deploy's gate passes the VPS stack (check_compose.py)", stackGate],
  ["the deploy's gate refuses an escaping stack", gateRefuses],
  ["docs links and commands", () => run("node", ["deploy/scripts/check-command-docs.mjs"])],
  ["backup restore test uses the stack's Postgres and SeaweedFS", sameImages],
  [
    "IDP context token limits match local llama-server (32768) and hosted Modal (131072)",
    idpContextPropagation,
  ],
];

if (existsSync(MODULES_COMPOSE)) {
  steps.push(
    [
      "compose config (modules: core-only)",
      () =>
        modulesComposeCheck([], {
          mustInclude: ["core-api", "core-worker", "web"],
          mustExclude: ["fraud-api", "fraud-worker", "idp-api", "idp-worker", "idp-migrate"],
        }),
    ],
    [
      "compose config (modules: fraud-only)",
      () =>
        modulesComposeCheck(["fraud"], {
          mustInclude: ["core-api", "core-worker", "fraud-worker", "web"],
          mustExclude: ["fraud-api", "idp-api", "idp-worker", "idp-migrate"],
        }),
    ],
    [
      "compose config (modules: idp-only)",
      () =>
        modulesComposeCheck(["idp"], {
          mustInclude: ["core-api", "core-worker", "idp-worker", "web"],
          mustExclude: ["fraud-api", "fraud-worker", "idp-api", "idp-migrate"],
        }),
    ],
    [
      "compose config (modules: full platform)",
      () =>
        modulesComposeCheck(["idp", "fraud"], {
          mustInclude: ["core-api", "core-worker", "idp-worker", "fraud-worker", "web"],
          mustExclude: ["fraud-api", "idp-api", "idp-migrate"],
        }),
    ],
  );
}

/** Dependabot updates compose files, not the images pinned in backup.sh: they must not drift. */
function sameImages() {
  const backupScript = readFileSync("deploy/vps/backup.sh", "utf8");
  const images = [
    ["deploy/vps/compose.yaml", /image: (postgres:\S+)/, /^POSTGRES_IMAGE="([^"]+)"/m],
    ["deploy/compose.modules.yaml", /image: (postgres:\S+)/, /^POSTGRES_IMAGE="([^"]+)"/m],
    ["deploy/vps/compose.yaml", /image: (chrislusf\/seaweedfs:\S+)/, /^SEAWEEDFS_IMAGE="([^"]+)"/m],
    [
      "deploy/compose.modules.yaml",
      /image: (chrislusf\/seaweedfs:\S+)/,
      /^SEAWEEDFS_IMAGE="([^"]+)"/m,
    ],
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

/** Local modular Compose must track llama-serve.mjs (32768) and VPS Compose must default to 131072. */
function idpContextPropagation() {
  const llamaScript = readFileSync("deploy/scripts/llama-serve.mjs", "utf8");
  const localDefault = llamaScript.match(/context:\s*"(\d+)"/)?.[1];
  if (!localDefault) {
    return {
      status: 1,
      stderr: "Could not read default context from deploy/scripts/llama-serve.mjs",
    };
  }
  const cases = [
    {
      label: "local compose default",
      args: ["compose", "-f", MODULES_COMPOSE, "--profile", "idp", "config", "--format", "json"],
      env: { ...modulesEnv(), IDP_INFERENCE_CONTEXT_TOKENS: "", LLAMACPP_CONTEXT: "" },
      expected: localDefault,
    },
    {
      label: "local compose LLAMACPP_CONTEXT override",
      args: ["compose", "-f", MODULES_COMPOSE, "--profile", "idp", "config", "--format", "json"],
      env: { ...modulesEnv(), IDP_INFERENCE_CONTEXT_TOKENS: "", LLAMACPP_CONTEXT: "65536" },
      expected: "65536",
    },
    {
      label: "VPS compose default",
      args: ["compose", "-f", "deploy/vps/compose.yaml", "config", "--format", "json"],
      env: { ...stackEnv(), IDP_INFERENCE_CONTEXT_TOKENS: "" },
      expected: "131072",
    },
  ];
  for (const item of cases) {
    const res = run("docker", item.args, undefined, item.env);
    if (res.status !== 0) return res;
    const parsed = JSON.parse(res.stdout);
    const actual = String(
      parsed?.services?.["idp-worker"]?.environment?.IDP_INFERENCE_CONTEXT_TOKENS ?? "",
    );
    if (actual !== item.expected) {
      return {
        status: 1,
        stderr: `${item.label}: expected IDP_INFERENCE_CONTEXT_TOKENS=${item.expected}, got ${actual || "(unset)"}`,
      };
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
