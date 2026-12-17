import { expect, test } from "@playwright/test";
import { fetchOidcEnabled, loginViaKeycloak } from "../helpers/auth";
import { KEYCLOAK_ADMIN, KEYCLOAK_VIEWER, WEB_URL } from "../helpers/env";
import {
  createWorkflow,
  dropWorkflow,
  openBuilder,
  openLaunchOptions,
  watchErrors,
} from "../helpers/ui";

// Both journeys enter credentials in fresh Keycloak sessions.
test.use({ trace: "off", screenshot: "off", video: "off" });

test("a viewer reads Core pages without write or admin controls", async ({ browser, request }) => {
  test.skip(!(await fetchOidcEnabled()), "OIDC disabled on this stack");
  const workflow = await createWorkflow(request);
  const context = await browser.newContext({
    baseURL: WEB_URL,
    storageState: { cookies: [], origins: [] },
  });
  const page = await context.newPage();
  try {
    await loginViaKeycloak(page, "/workflows", KEYCLOAK_VIEWER);
    const watch = watchErrors(page);

    const nav = page.getByRole("navigation", { name: "Main" });
    await expect(nav.getByRole("link", { name: /^Admin/ })).toHaveCount(0);
    await expect(page.getByRole("link", { name: "New workflow" })).toHaveCount(0);

    await openBuilder(page, workflow.id);
    await expect(page.getByRole("button", { name: "Save draft" })).toHaveCount(0);
    await expect(page.getByRole("button", { name: "Add field" })).toBeDisabled();

    await nav.getByRole("link", { name: /^Settings/ }).click();
    await expect(page.getByRole("heading", { name: "Your account" })).toBeVisible();
    await expect(
      page.getByRole("definition").filter({ hasText: KEYCLOAK_VIEWER.name }),
    ).toBeVisible();
    await expect(page).not.toHaveURL(/unauthorized/);
    watch.expectNoErrors();

    await page.getByRole("button", { name: "Change my password" }).click();
    await expect(page.locator("#password-new")).toBeVisible();
  } finally {
    await context.close();
    await dropWorkflow(request, workflow.id);
  }
});

test("an operator edits a workflow and leaves publishing to an administrator", async ({
  page,
  request,
}) => {
  test.skip(!(await fetchOidcEnabled()), "OIDC disabled on this stack");
  const workflow = await createWorkflow(request);
  try {
    await openBuilder(page, workflow.id);
    await page
      .getByRole("toolbar", { name: "Steps" })
      .getByRole("button", { name: /Test & deploy/ })
      .click();
    await expect(page.getByText(/Only an administrator of your company can publish/)).toBeVisible();
    await expect(page.getByRole("button", { name: "Publish version" })).toHaveCount(0);
    const refused = await page.request.post(
      `${WEB_URL}/api/core/v1/workflows/${workflow.id}/publish`,
      { headers: { Origin: new URL(WEB_URL).origin }, data: { expected_revision: 1 } },
    );
    expect(refused.status()).toBe(403);
  } finally {
    await dropWorkflow(request, workflow.id);
  }
});

test.describe("independent review", () => {
  test("a single retried upload reaches a different reviewer while viewers stay read-only", async ({
    page,
    browser,
  }) => {
    const name = `Retry review ${crypto.randomUUID()}`;
    const drawer = page.getByRole("dialog", { name: "New case" });
    await page.goto("/cases?new=1");
    await openLaunchOptions(drawer);
    await drawer.getByLabel("Your reference").fill(name);
    for (const stage of ["Check authenticity", "Read and check the rules"]) {
      const toggle = drawer.getByRole("checkbox", { name: new RegExp(stage) });
      if (await toggle.isChecked()) await toggle.press("Space");
    }
    await drawer.getByRole("checkbox", { name: /Approval by two people/ }).press("Space");
    await drawer
      .locator('input[type="file"]')
      .setInputFiles("e2e/fixtures/documents/commercial-invoice.png");
    const endpoint = `${WEB_URL}/api/core/v1/pipelines`;
    const keys: (string | undefined)[] = [];
    page.on("request", (request) => {
      if (request.method() === "POST" && request.url() === endpoint)
        keys.push(request.headers()["idempotency-key"]);
    });
    // Interrupt before Core receives the body. The committed-response case is covered separately.
    await page.route(endpoint, (route) => route.abort("connectionreset"), { times: 1 });
    await drawer.getByRole("button", { name: "Start the case" }).click();
    const retry = drawer.getByRole("button", { name: "Retry launch" });
    await expect(retry).toBeEnabled();
    const [accepted] = await Promise.all([page.waitForResponse(endpoint), retry.dblclick()]);
    expect(accepted.status()).toBe(202);
    const run = await accepted.json();
    const path = `/cases/${run.case_id}?pipelineId=${run.id}`;
    await expect(page).toHaveURL(`${WEB_URL}${path}`);
    expect(keys[0]).toBeTruthy();
    expect(keys).toEqual([keys[0], keys[0]]);
    const submit = page.getByRole("button", { name: "Send for approval" });
    await expect(submit).toBeEnabled();
    const readRun = async () => (await page.request.get(`${endpoint}/${run.id}`)).json();
    const approvalId = (await readRun()).latest_approval_id;
    const approval = `${WEB_URL}/api/core/v1/approvals/${approvalId}`;
    const headers = { Origin: new URL(WEB_URL).origin };
    const viewer = await browser.newContext({
      baseURL: WEB_URL,
      storageState: { cookies: [], origins: [] },
    });
    const checker = await browser.newContext({
      baseURL: WEB_URL,
      storageState: { cookies: [], origins: [] },
    });
    try {
      const reader = await viewer.newPage();
      await loginViaKeycloak(reader, "/cases", KEYCLOAK_VIEWER);
      await reader.goto(path);
      await expect(reader.getByRole("button", { name: "Send for approval" })).toBeDisabled();
      await expect(reader.getByRole("button", { name: "Correct", exact: true })).toHaveCount(0);
      expect((await viewer.request.post(`${approval}/make`, { headers, data: {} })).status()).toBe(
        403,
      );
      await submit.click({ timeout: 10_000 });
      await expect(page.getByText(/so someone else must decide/i).first()).toBeVisible();
      await expect(page.getByRole("button", { name: "Approve", exact: true })).toBeDisabled();
      const submitted = await (await page.request.get(approval)).json();
      expect(submitted.status).toBe("waiting_checker");
      const data = { decision: "approved", expected_updated_at: submitted.updated_at };
      for (const client of [viewer.request, page.request]) {
        expect((await client.post(`${approval}/check`, { headers, data })).status()).toBe(403);
      }
      const reviewer = await checker.newPage();
      await loginViaKeycloak(reviewer, "/cases", KEYCLOAK_ADMIN);
      await reviewer.goto(path);
      await reviewer.getByLabel("Decision note").fill("Reviewed the uploaded sample");
      await reviewer.getByRole("button", { name: "Approve", exact: true }).click();
      await reviewer
        .getByRole("alertdialog")
        .getByRole("button", { name: "Approve", exact: true })
        .click();
      await expect(reviewer.getByText("Decision receipt")).toBeVisible();
      await expect.poll(async () => (await readRun()).status).toBe("done");
      const decided = await (await page.request.get(approval)).json();
      expect(decided.status).toBe("approved");
      expect(decided.maker_sub).toBe(submitted.maker_sub);
      expect(decided.checker_sub).toBeTruthy();
      expect(decided.checker_sub).not.toBe(submitted.maker_sub);
      await expect(page.getByText("Decision receipt")).toBeVisible();
    } finally {
      await Promise.all([viewer.close(), checker.close()]);
    }
  });
});
