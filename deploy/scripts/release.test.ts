import { expect, test } from "bun:test";
import { spawnSync } from "node:child_process";
import { existsSync, mkdtempSync, readFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

// Keep Bun runtime globals out of the Next.js application's types.
declare const Bun: { YAML: { parse(source: string): unknown } };

type Workflow = { jobs: Record<string, { steps: { id?: string; run?: string }[] }> };

function step(workflow: string, job: string, id: string) {
  const source = readFileSync(`.github/workflows/${workflow}.yml`, "utf8");
  const spec = Bun.YAML.parse(source) as Workflow;
  const script = spec.jobs[job].steps.find((s) => s.id === id)?.run;
  if (!script) throw new Error(`Missing ${workflow} step ${id}`);
  return script;
}

const stack = step("deploy", "deploy", "stack");
const smoke = step("deploy", "deploy", "smoke");
const images = step("deploy", "deploy", "images");

// Run the shipped Bash with fake external commands and no inherited credentials.
function run(script: string) {
  const cwd = mkdtempSync(join(tmpdir(), "repody-release-"));
  const bash =
    process.platform === "win32"
      ? join(process.env.ProgramFiles ?? "C:/Program Files", "Git/bin/bash.exe")
      : "bash";
  try {
    const result = spawnSync(bash, ["-eo", "pipefail", "-c", script], {
      cwd,
      encoding: "utf8",
      env: {
        NODE_ENV: "test",
        PATH: process.env.PATH,
        SystemRoot: process.env.SystemRoot,
        GITHUB_OUTPUT: "outputs",
        RUNNER_TEMP: ".",
        GITHUB_EVENT_NAME: "push",
        GITHUB_REPOSITORY_OWNER: "Example",
        GITHUB_REPOSITORY: "Example/test",
        PROJECT: "repody",
        VERSION: "0123456789ab",
      },
    });
    if (result.error) throw result.error;
    return { code: result.status, output: result.stdout + result.stderr };
  } finally {
    rmSync(cwd, { recursive: true, force: true });
  }
}

test("only a manual bootstrap can proceed without a tester, never an SSH error", () => {
  const missing = 'tailscale() { if [[ "$*" == *awk* ]]; then echo missing; fi; }';
  expect(run(`${missing}\n${stack}`).code).toBe(1);
  expect(run(`${missing}\nGITHUB_EVENT_NAME=workflow_dispatch\n${stack}`).code).toBe(0);
  expect(run(`tailscale() { if [[ "$*" == *awk* ]]; then return 255; fi; }\n${stack}`).code).toBe(
    255,
  );
});

// Run the shipped provisioning script with a fake container and Keycloak CLI.
const tester = readFileSync("deploy/keycloak/setup-tester-client.sh", "utf8").replace(
  "kc=/opt/keycloak/bin/kcadm.sh",
  "kc=fake_kcadm",
);
const provision = `
printf '%s\\n' TESTER_CLIENT_SECRET=fixture DEPLOYMENT_ENVIRONMENT=staging APP_HOST=example.test UI_TESTER_PASSWORD=fixture > .env
fake_kcadm() {
  case "$1 $2" in
    "get clients") echo client-id ;;
    "get clients/client-id/service-account-user") printf '%s\\n' "$account" ;;
    "get roles/operator") echo role-id,operator ;;
    "get roles/admin") echo admin-id,admin ;;
    "get groups") echo group-id,client-repody-test ;;
    "get users")
      [[ "$*" == *email=tester@example.test* ]] || return 1
      if [[ ! -f new-tester ]]; then echo browser-id; fi ;;
    "create users")
      [[ -f new-tester && "$*" == *"-i -f -"* && "$*" != *fixture* ]] || return 1
      grep -Fxq '{"credentials":[{"type":"password","value":"fixture","temporary":false}]}' || return 1
      echo new-browser-id ;;
    "add-roles "*) echo "$*" ;;
    "update users/"*/groups/*) echo "$2" ;;
    "config credentials"|"update clients/client-id"|"create clients/client-id/scope-mappings/realm") ;;
    *) return 1 ;;
  esac
}
docker() {
  [[ "$*" != *fixture* ]] || return 1
  export -f fake_kcadm
  export account KC_BOOTSTRAP_ADMIN_USERNAME=admin KC_BOOTSTRAP_ADMIN_PASSWORD=fixture
  "$BASH" -euc "\${!#}"
}
${tester}`;

test("provisioning binds each tester's role and group to the same Keycloak ID", () => {
  const result = run(`account=service-id\n${provision}`);
  expect(result.code).toBe(0);
  expect(result.output).toContain("--uid service-id --rolename admin");
  expect(result.output).not.toContain("--uid browser-id --rolename admin");
  for (const id of ["service-id", "browser-id"]) {
    expect(result.output).toContain(`--uid ${id} --rolename operator`);
    expect(result.output).toContain(`users/${id}/groups/group-id`);
  }
});

test("a new browser tester gets an initial password on stdin during creation", () => {
  const result = run(`account=service-id\ntouch new-tester\n${provision}`);
  expect(result.code).toBe(0);
  expect(result.output).toContain("--uid new-browser-id --rolename operator");
  expect(result.output).toContain("users/new-browser-id/groups/group-id");
});

test("an absent or ambiguous service account stops provisioning before role assignment", () => {
  for (const account of ["", "first\nsecond"]) {
    const result = run(`account='${account}'\n${provision}`);
    expect(result.code).toBe(1);
    expect(result.output).toContain("Expected one Keycloak ID for tester service account");
    expect(result.output).not.toContain("add-roles");
  }
});

test("smoke needs both the completion marker and a successful remote command", () => {
  const success = "echo 'smoke test passed in 33 s'";
  expect(run(`SMOKE_INCLUDE_MODEL=false\ntailscale() { echo partial; }\n${smoke}`).code).toBe(1);
  expect(
    run(`SMOKE_INCLUDE_MODEL=false\ntailscale() { ${success}; return 255; }\n${smoke}`).code,
  ).toBe(255);
  expect(run(`SMOKE_INCLUDE_MODEL=false\ntailscale() { ${success}; }\n${smoke}`).code).toBe(0);
  expect(smoke).toContain("SMOKE_INCLUDE_MODEL=${SMOKE_INCLUDE_MODEL}");
});

const registry = `
digest=sha256:$(printf '%064d' 1)
jq() { cat; }
`;

test("the deploy pins all five images to the digests master's build signed", () => {
  const result = run(`${registry}
cosign() {
  [[ "$*" == *"--certificate-identity https://github.com/Example/test/.github/workflows/images-ghcr.yml@refs/heads/master "* ]] || return 1
  echo "$digest"
}
${images}
cat release.env`);
  expect(result.code).toBe(0);
  expect(result.output).toContain("REPODY_VERSION=0123456789ab");
  expect(
    result.output.match(
      /^REPODY_[A-Z]+_IMAGE=ghcr\.io\/example\/repody-[a-z]+:0123456789ab@sha256:0{63}1$/gm,
    ),
  ).toHaveLength(5);
});

test.each([
  ["an invalid signature", 'cosign() { [[ "$2" != *keycloak* ]] && echo "$digest"; }'],
  ["a missing digest", "cosign() { echo null; }"],
])("the deploy stops on %s", (_, fault) => {
  expect(run(`${registry}\n${fault}\n${images}`).code).toBe(1);
});

test("only a master build's 12-character commit can be deployed", () => {
  const inputs = step("deploy", "deploy", "inputs");
  const check = (version: string) =>
    run(
      `HOST=host APP_HOST=app.example.test VERSION='${version}'\ngh() { echo full-sha; }\n${inputs}`,
    ).code;
  expect(check("0123456789ab")).toBe(0);
  for (const version of ["1.2.3", "master", "0123456789ab; true", ""]) {
    expect(check(version)).toBe(1);
  }
});

test("reconcile-realm.sh applies only safe policy fields from realm-repody.production.json without leaking secrets", () => {
  const realmJsonPath = join(process.cwd(), "deploy/keycloak/realm-repody.production.json").replace(
    /\\/g,
    "/",
  );
  const winVenvPython = join(process.cwd(), ".venv/Scripts/python.exe");
  const pythonBin =
    process.platform === "win32"
      ? existsSync(winVenvPython)
        ? `"${winVenvPython.replace(/\\/g, "/")}"`
        : "uv run python"
      : "python3";
  const reconcile = readFileSync("deploy/keycloak/reconcile-realm.sh", "utf8")
    .replace("kc=/opt/keycloak/bin/kcadm.sh", "kc=fake_kcadm")
    .replaceAll("python3", pythonBin);
  const result = run(`
fake_kcadm() {
  case "$1 $2" in
    "config credentials") ;;
    "update realms/repody")
      payload="$(cat)"
      echo "PATCH=$payload" >&2
      [[ "$payload" != *AUTH_KEYCLOAK_CLIENT_SECRET* ]] || return 1
      [[ "$payload" != *REPODY_ADMIN_INITIAL_PASSWORD* ]] || return 1
      [[ "$payload" != *'"users"'* ]] || return 1
      [[ "$payload" != *'"clients"'* ]] || return 1
      ;;
    "update authentication/required-actions/"*) echo "ACTION=$2 $(cat)" >&2 ;;
    *) return 1 ;;
  esac
}
docker() {
  if [[ "$*" == *"cat /opt/keycloak/data/import/realm-repody.json"* ]]; then
    cat "${realmJsonPath}"
    return 0
  fi
  export -f fake_kcadm
  export KC_BOOTSTRAP_ADMIN_USERNAME=admin KC_BOOTSTRAP_ADMIN_PASSWORD=fixture
  "$BASH" -euc "\${!#}"
}
${reconcile}
`);
  expect(result.code).toBe(0);
  expect(result.output).toContain("repody realm policy reconciled.");
  expect(result.output).toContain('"accessTokenLifespan": 300');
  expect(result.output).toContain('"bruteForceProtected": true');
  expect(result.output).toContain('"defaultLocale": "fr"');
});

test("VPS compose enables alerting contact point, Alloy readiness/OOM/backup routing, and Loki rate limits", () => {
  const compose = readFileSync("deploy/vps/compose.yaml", "utf8");
  expect(compose).toContain("GRAFANA_ALERT_WEBHOOK_URL");
  expect(compose).toContain("repody-webhook");
  expect(compose).toContain("repody-oom-kill");
  expect(compose).toContain("repody-pipeline-dispatch-deferred");
  expect(compose).toContain("GET /-/ready HTTP/1.1");
  expect(compose).toContain('loki.source.journal "kernel"');
  expect(compose).toContain('matches    = "_TRANSPORT=kernel"');
  expect(compose).toContain("ingestion_rate_mb: 4");
  expect(compose).toContain("max_entries_limit_per_query: 5000");
  // Backup journal logs must flow through loki.process.stack (not straight to loki.write.local).
  const backupBlock = compose.slice(
    compose.indexOf('loki.source.journal "backup"'),
    compose.indexOf('loki.source.journal "kernel"'),
  );
  expect(backupBlock).toContain("forward_to = [loki.process.stack.receiver]");
});

test("publish scans exact built image digests with Trivy before signing and blocks on findings", () => {
  const source = readFileSync(".github/workflows/images-ghcr.yml", "utf8");
  const spec = Bun.YAML.parse(source) as Workflow;
  const steps = spec.jobs.publish.steps;
  const repoIdx = steps.findIndex((s) => s.id === "trivy-repo");
  const bakeIdx = steps.findIndex((s) => s.id === "bake");
  const imageIdx = steps.findIndex((s) => s.id === "trivy-images");
  const signIdx = steps.findIndex((s) => (s.run ?? "").includes("cosign sign"));
  expect(repoIdx).toBeGreaterThan(-1);
  expect(bakeIdx).toBeGreaterThan(repoIdx);
  expect(imageIdx).toBeGreaterThan(bakeIdx);
  expect(signIdx).toBeGreaterThan(imageIdx);

  const trivyImages = step("images-ghcr", "publish", "trivy-images");
  const digests = `
REGISTRY=ghcr.io/example
DIGEST_CORE=sha256:${"1".repeat(64)}
DIGEST_IDP=sha256:${"2".repeat(64)}
DIGEST_FRAUD=sha256:${"3".repeat(64)}
DIGEST_WEB=sha256:${"4".repeat(64)}
DIGEST_KEYCLOAK=sha256:${"5".repeat(64)}
`;
  const pass = run(`${digests}trivy() { echo "scanned $*"; }\n${trivyImages}`);
  expect(pass.code).toBe(0);
  expect(pass.output).toContain(`ghcr.io/example/repody-core@sha256:${"1".repeat(64)}`);
  expect(pass.output).toContain(`ghcr.io/example/repody-keycloak@sha256:${"5".repeat(64)}`);

  const fail = run(
    `${digests}trivy() { [[ "$*" == *repody-fraud* ]] && return 1 || return 0; }\n${trivyImages}`,
  );
  expect(fail.code).toBe(1);
});

test("ci.yml covers lockfiles and config in platform filter, drops dead cache-to, and gates publish on release changes", () => {
  const source = readFileSync(".github/workflows/ci.yml", "utf8");
  const spec = Bun.YAML.parse(source) as {
    jobs: {
      changes: { steps: { id?: string; with?: { filters?: string } }[] };
      platform: { env?: Record<string, string>; steps: { with?: { set?: string } }[] };
      publish: { if?: string; needs?: string[] };
    };
  };
  const filterStep = spec.jobs.changes.steps.find((s) => s.id === "filter");
  const filters = filterStep?.with?.filters ?? "";
  for (const required of [
    "'pyproject.toml'",
    "'uv.lock'",
    "'next.config.ts'",
    "'.dockerignore'",
    "'services/*/Dockerfile.dockerignore'",
    "'deploy/vps/compose.yaml'",
    "'instrumentation.ts'",
    "'instrumentation-client.ts'",
    "release:",
  ]) {
    expect(filters).toContain(required);
  }
  expect(spec.jobs.platform.env?.SAVE_CACHE).toBeUndefined();
  const bakeSet = spec.jobs.platform.steps.map((s) => s.with?.set ?? "").join("\n");
  expect(bakeSet).not.toContain("cache-to=");
  expect(spec.jobs.publish.needs).toContain("changes");
  expect(spec.jobs.publish.if).toContain("needs.changes.outputs.release == 'true'");
});

test("deploy.yml checks all profiled VPS services through check_compose.py", () => {
  const composeCheck = step("deploy", "deploy", "compose-check");
  expect(composeCheck).toContain("--profile '*'");
  expect(composeCheck).toContain(
    "--expect-services alloy,loki,grafana,bugsink,bugsink-init,bugsink-project",
  );
});
