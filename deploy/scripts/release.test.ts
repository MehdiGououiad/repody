import { expect, test } from "bun:test";
import { spawnSync } from "node:child_process";
import { mkdtempSync, readFileSync, rmSync } from "node:fs";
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
const staging = step("release", "promote", "staging");
const promote = step("release", "promote", "promote");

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
        TARGET: "staging",
        VERSION: "1.2.3",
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
  expect(run(`tailscale() { echo partial; }\n${smoke}`).code).toBe(1);
  expect(run(`tailscale() { ${success}; return 255; }\n${smoke}`).code).toBe(255);
  expect(run(`tailscale() { ${success}; }\n${smoke}`).code).toBe(0);
});

const fixture = `
digest=sha256:$(printf '%064d' 1)
cosign() { echo "$digest"; }
jq() { cat; }
docker() { if [[ "$3" == create ]]; then echo tagged; else echo "$digest"; fi; }
gh() {
  if [[ "$1" == api ]]; then echo '12 3'; return; fi
  [[ "$*" == 'run download 12 --name staged-images-3 --dir ./staging' ]]
  mkdir staging
  cp staged-images.txt staging/
}
${images}
${staging}
`;

test("a missing run or missing receipt stops promotion", () => {
  expect(run(`gh() { return 0; }\n${staging}`).code).toBe(1);
  expect(
    run(`gh() { if [[ "$1" == api ]]; then echo '12 3'; else return 2; fi; }\n${staging}`).code,
  ).toBe(2);
});

test.each([
  ["missing image", "sed -i '5d' staging/staged-images.txt"],
  ["wrong repository", "sed -i 's/repody-web/repody-core/' staging/staged-images.txt"],
  ["invalid final signature", 'cosign() { [[ "$2" != *keycloak* ]]; }'],
])("promotion stops before the first tag changes on %s", (_, fault) => {
  const result = run(`${fixture}\n${fault}\n${promote}`);
  expect(result.code).toBe(1);
  expect(result.output).not.toContain("tagged");
});

test("promotion tags all five verified images", () => {
  const success = run(`${fixture}\n${promote}`);
  expect(success.code).toBe(0);
  expect(success.output.match(/^tagged$/gm)).toHaveLength(5);
});

test("only manual rollback can resolve production images without a receipt", () => {
  const rollback = `${fixture}\nTARGET=production`;
  expect(run(`${rollback}\n${images}`).code).toBe(1);
  expect(run(`${rollback}\nGITHUB_EVENT_NAME=workflow_dispatch\n${images}`).code).toBe(0);
});

test("production rejects a changed image even when its signature verifies", () => {
  const production = `${fixture}\nTARGET=production\nEXPECTED_IMAGES=$(cut -d= -f2 outputs)`;
  expect(run(`${production}\n${images}`).code).toBe(0);
  expect(run(`${production}\ndigest=sha256:$(printf '%064d' 2)\n${images}`).code).toBe(1);
});
