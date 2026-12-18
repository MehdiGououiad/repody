import path from "node:path";
import { expect, test, type APIRequestContext, type Page } from "@playwright/test";
import { loseNextResponse, openLaunchOptions } from "../helpers/ui";
import { MANAGER_STORAGE_PATH, WEB_URL } from "../helpers/env";

const base = process.env.E2E_COMPOSE_WEB_URL ?? WEB_URL;
test.skip(process.env.E2E_COMPOSE_MODE === "fraud", "Requires the IDP module.");

const api = (relative: string) => `${base}/api/core/v1${relative}`;

test("recovers a committed review launch after a lost response and reload", async ({ page }) => {
  const name = `Interrupted review ${crypto.randomUUID()}`;
  const drawer = page.getByRole("dialog", { name: "New case" });
  const launch = drawer.getByRole("button", { name: "Start the case" });
  const reference = drawer.getByLabel("Your reference");
  const url = `${base}/cases?new=1`;
  async function prepareReview() {
    await page.goto(url);
    await openLaunchOptions(drawer);
    await reference.fill(name);
    for (const stage of ["Check authenticity", "Read and check the rules"]) {
      const toggle = drawer.getByRole("checkbox", { name: new RegExp(stage) });
      if (await toggle.isChecked()) await toggle.press("Space");
    }
    await drawer.getByRole("checkbox", { name: /Approval by two people/ }).press("Space");
    await expect(drawer.getByRole("checkbox", { name: /authenticity after/ })).toHaveCount(0);
  }
  const calls: string[] = [];
  const launchKeys: string[] = [];
  page.on("request", (request) => {
    if (request.method() === "POST" && request.url().startsWith(api("/"))) {
      calls.push(new URL(request.url()).pathname);
      if (request.url() === api("/pipelines")) {
        launchKeys.push(request.headers()["idempotency-key"] ?? "");
      }
    }
  });
  await prepareReview();
  let committed: { case_id: string; id: string } | undefined;
  await page.route(
    api("/pipelines"),
    async (route) => {
      const response = await route.fetch();
      expect(response.status()).toBe(202);
      committed = await response.json();
      await route.abort("connectionreset");
    },
    { times: 1 },
  );
  await launch.click();
  const retry = drawer.getByRole("button", { name: "Retry launch" });
  await expect(retry).toBeVisible();
  expect(committed).toBeDefined();
  await prepareReview();
  await expect(launch).toHaveCount(0);
  await expect(retry).toBeEnabled();
  expect(calls).toEqual(["/api/core/v1/pipelines"]);
  await retry.click();
  await expect(page).toHaveURL(`${base}/cases/${committed?.case_id}?pipelineId=${committed?.id}`);
  expect(launchKeys[0]).toBeTruthy();
  expect(launchKeys).toEqual([launchKeys[0], launchKeys[0]]);
  expect(calls).toEqual(["/api/core/v1/pipelines", "/api/core/v1/pipelines"]);

  await page.goto(url);
  await page.reload();
  const existing = drawer.getByRole("link", { name: "Open it" });
  await expect(existing).toHaveAttribute(
    "href",
    `/cases/${committed?.case_id}?pipelineId=${committed?.id}`,
  );
  expect(calls).toEqual(["/api/core/v1/pipelines", "/api/core/v1/pipelines"]);
});

test("refreshes case status and checkpoint after a temporary pipeline outage and browser reconnect", async ({
  page,
  request,
}) => {
  const name = `Reconnect case ${crypto.randomUUID()}`;
  const drawer = page.getByRole("dialog", { name: "New case" });
  await page.goto(`${base}/cases?new=1`);
  await openLaunchOptions(drawer);
  await drawer.getByLabel("Your reference").fill(name);
  for (const stage of ["Check authenticity", "Read and check the rules"]) {
    const toggle = drawer.getByRole("checkbox", { name: new RegExp(stage) });
    if (await toggle.isChecked()) await toggle.press("Space");
  }
  await drawer.getByRole("checkbox", { name: /Approval by two people/ }).press("Space");

  let failing = true;
  await page.route(api("/pipelines/*"), async (route) => {
    if (failing && route.request().method() === "GET") {
      await route.fulfill({
        status: 503,
        contentType: "application/json",
        body: JSON.stringify({ detail: "Temporary outage" }),
      });
      return;
    }
    await route.continue();
  });

  await drawer.getByRole("button", { name: "Start the case" }).click();
  await expect(page).toHaveURL(/\/cases\/case-[^/?]+\?pipelineId=pipe-[^&]+$/);
  const refresh = page.getByRole("button", { name: "Refresh status" });
  await expect(refresh).toBeVisible({ timeout: 20_000 });

  failing = false;
  await refresh.click();
  await expect(page.getByRole("button", { name: "Send for approval" })).toBeVisible({
    timeout: 15_000,
  });

  const headers = { Origin: new URL(base).origin };
  const created = await request.post(api("/cases"), {
    headers,
    data: { external_ref: `Online refresh ${crypto.randomUUID()}`, input_payload: { amount: 10 } },
  });
  expect(created.status()).toBe(201);
  const standalone = await created.json();
  const opened = await request.post(api("/approvals"), {
    headers,
    data: {
      case_id: standalone.id,
      stage_name: "four_eyes_gate",
      payload_snapshot: { amount: 10 },
    },
  });
  expect(opened.status()).toBe(201);
  const approval = await opened.json();

  await page.goto(`${base}/cases/${standalone.id}?approvalId=${approval.id}`);
  await expect(page.getByText("To check", { exact: true }).first()).toBeVisible();

  await page.evaluate(() => window.dispatchEvent(new Event("offline")));
  const submitted = await request.post(api(`/approvals/${approval.id}/make`), {
    headers,
    data: {
      overrides: [],
      note: "Submitted in background",
      expected_updated_at: approval.updated_at,
    },
  });
  expect(submitted.status()).toBe(200);

  await page.evaluate(() => window.dispatchEvent(new Event("online")));
  await expect(page.getByText("To approve", { exact: true }).first()).toBeVisible({
    timeout: 15_000,
  });
});

test("a standalone upload survives a lost response and reload", async ({ page }) => {
  const name = `Standalone ${crypto.randomUUID()}`;
  const drawer = page.getByRole("dialog", { name: "New case" });
  const launch = drawer.getByRole("button", { name: "Start the case" });
  const retry = drawer.getByRole("button", { name: "Retry launch" });
  const review = drawer.getByRole("checkbox", { name: /Approval by two people/ });
  async function prepare() {
    await page.goto(`${base}/cases?new=1`);
    await openLaunchOptions(drawer);
    await drawer.getByLabel("Your reference").fill(name);
    for (const stage of [
      "Check authenticity",
      "Read and check the rules",
      "Approval by two people",
    ]) {
      const toggle = drawer.getByRole("checkbox", { name: new RegExp(stage) });
      if (await toggle.isChecked()) await toggle.press("Space");
    }
    await drawer
      .locator('input[type="file"]')
      .setInputFiles(path.join("e2e", "fixtures", "documents", "commercial-invoice.png"));
  }

  await prepare();
  await loseNextResponse(page, "/api/core/v1/cases/with-files");
  const [response] = await Promise.all([
    page.waitForResponse(api("/cases/with-files")),
    launch.click(),
  ]);
  expect(response.status()).toBe(201);
  const original = await response.json();
  await expect(retry).toBeVisible();
  await prepare();
  await expect(retry).toBeEnabled();
  await review.press("Space");
  await expect(retry).toBeDisabled();
  await review.press("Space");
  await retry.click();
  await expect(page).toHaveURL(`${base}/cases/${original.id}`);
  await expect(page.getByRole("heading", { level: 1, name })).toBeVisible();
  await expect(page.getByRole("heading", { name: "Files (1)" })).toBeVisible();
  await expect(page.getByText(original.artifacts[0].sha256.slice(0, 10))).toBeVisible();
  const document = page.getByRole("region", { name: "Document" });
  await expect(document.getByRole("img", { name: "Page 1" })).toBeVisible();
  await expect(document.getByText("Page 1 of 1")).toBeVisible();
});

async function prepareLaunch(page: Page, request: APIRequestContext, scenario: string) {
  const name = `${scenario} ${crypto.randomUUID().slice(0, 8)}`;
  const headers = { Origin: new URL(base).origin };
  async function publish(workflowName: string): Promise<string> {
    const workflow = await request.post(api("/workflows"), {
      headers,
      data: {
        name: workflowName,
        definition: {
          documents: [
            { id: "invoice", documentType: "Invoice", markdownExtraction: true },
            { id: "statement", documentType: "Bank statement", markdownExtraction: true },
          ],
        },
      },
    });
    expect(workflow.status()).toBe(201);
    const { id } = await workflow.json();
    const published = await request.post(api(`/workflows/${id}/publish`), {
      headers,
      data: { expected_revision: 1 },
    });
    expect(published.status()).toBe(200);
    return id;
  }
  // Two, because the only published workflow is chosen on its own.
  await publish(`${name} (other)`);
  const workflowId = await publish(name);

  const legacyRequests: string[] = [];
  const caseWrites: string[] = [];
  page.on("request", (event) => {
    if (
      event.method() === "POST" &&
      (event.url().startsWith(api("/cases")) || event.url() === api("/pipelines"))
    )
      caseWrites.push(event.url());
    if (new URL(event.url()).pathname === "/api/v1/workflows") legacyRequests.push(event.url());
  });
  await page.goto(`${base}/cases?new=1`);
  const drawer = page.getByRole("dialog");
  await expect(drawer.getByRole("heading", { name: "New case" })).toBeVisible();
  await openLaunchOptions(drawer);
  await drawer.getByLabel("Your reference").fill("Core workflow browser smoke");
  for (const stage of ["Check authenticity", "Approval by two people"]) {
    const toggle = drawer.getByRole("checkbox", { name: new RegExp(stage) });
    if (await toggle.isChecked()) await toggle.press("Space");
  }
  const fixtures = path.join(process.cwd(), "e2e", "fixtures", "documents");
  await drawer
    .locator('input[type="file"]')
    .setInputFiles([path.join(fixtures, "bank-statement.pdf"), path.join(fixtures, "Facture.pdf")]);
  const chooseStatement = drawer.getByLabel(/Template for file 1.*bank-statement.pdf/);
  const chooseInvoice = drawer.getByLabel(/Template for file 2.*Facture.pdf/);
  const selector = drawer.getByLabel("Workflow", { exact: true });
  await expect(selector).toBeEnabled();
  await expect(chooseStatement).toHaveCount(0);
  await drawer.getByRole("button", { name: "Start the case" }).click();
  await expect(drawer.getByRole("alert")).toHaveText(/Choose a workflow before starting/);
  await selector.press("Space");
  await page.getByRole("option", { name: `${name} · v1`, exact: true }).click();
  await expect(chooseStatement).toBeVisible();
  await drawer.getByRole("button", { name: "Start the case" }).click();
  await expect(drawer.getByRole("alert")).toHaveText(/Assign a template to each file/);
  await chooseStatement.press("Space");
  await page
    .getByRole("listbox", { name: /Template for file 1/ })
    .getByRole("option", { name: "Bank statement", exact: true })
    .click();
  await chooseInvoice.press("Space");
  await page
    .getByRole("listbox", { name: /Template for file 2/ })
    .getByRole("option", { name: "Invoice", exact: true })
    .click();
  expect(caseWrites).toEqual([]);
  return { drawer, workflowId, name, legacyRequests, caseWrites };
}

test("starts one case per file and keeps the refused one to send again", async ({ page }) => {
  const version = { workflow_id: "wf-one", version: 1 };
  await page.route("**/api/core/v1/workflows?**", (route) =>
    route.fulfill({ json: [{ id: "wf-one", name: "Invoices", published_version: 1 }] }),
  );
  await page.route(api("/workflows/wf-one/versions/1"), (route) =>
    route.fulfill({
      json: { ...version, definition: { documents: [{ id: "d1", documentType: "Invoice" }] } },
    }),
  );
  const keys: string[] = [];
  await page.route(api("/pipelines"), async (route) => {
    const sent = route.request();
    keys.push(sent.headers()["idempotency-key"] ?? "");
    if (sent.postDataBuffer()?.includes("locked.pdf")) {
      await route.fulfill({
        status: 422,
        contentType: "application/problem+json",
        body: JSON.stringify({
          detail: "Locked",
          code: "file_locked",
          params: { name: "locked.pdf" },
        }),
      });
      return;
    }
    await route.fulfill({ status: 202, json: { id: "pipe-1", case_id: "case-1" } });
  });

  await page.goto(`${base}/cases?new=1`);
  const drawer = page.getByRole("dialog", { name: "New case" });
  // The chosen workflow comes from the browser, so the page is ready to take files.
  await expect(drawer.getByLabel("Workflow", { exact: true })).toHaveText(/Invoices/);
  const pdf = (name: string) => ({
    name,
    mimeType: "application/pdf",
    buffer: Buffer.from("%PDF-1.7"),
  });
  await drawer
    .locator('input[type="file"]')
    .setInputFiles([pdf("first.pdf"), pdf("locked.pdf"), pdf("third.pdf")]);
  await expect(drawer.getByRole("checkbox", { name: "One case per file" })).toBeChecked();
  await drawer.getByRole("button", { name: "Launch 3 cases" }).click();

  await expect(page.getByText("2 cases started.")).toBeVisible();
  await expect(drawer.getByText(/locked\.pdf” is protected by a password/)).toBeVisible();
  await expect(drawer.getByText("first.pdf")).toHaveCount(0);
  await expect(drawer.getByRole("button", { name: "Launch 1 case" })).toBeEnabled();
  expect(new Set(keys).size).toBe(3);
});

// Publishing is for the company's administrators.
test.describe("with a published workflow", () => {
  test.use({ storageState: MANAGER_STORAGE_PATH });

  for (const change of ["removed", "republished"]) {
    test(`stops before upload when the selected workflow is ${change}`, async ({
      page,
      request,
    }) => {
      const { drawer, workflowId, name, caseWrites } = await prepareLaunch(
        page,
        request,
        `Selection ${change}`,
      );
      await page.route("**/api/core/v1/workflows?**", (route) =>
        route.fulfill({
          json: change === "removed" ? [] : [{ id: workflowId, name, published_version: 2 }],
        }),
      );
      await drawer.getByRole("button", { name: "Start the case" }).click();
      await expect(drawer.getByRole("alert")).toHaveText(/selected version is no longer available/);
      await expect(drawer.getByLabel(/Template for file 1/)).toHaveCount(0);
      expect(caseWrites).toEqual([]);
    });
  }

  test("launches a published Core workflow with a template for each uploaded file", async ({
    page,
    request,
  }) => {
    test.skip(!process.env.E2E_COMPOSE_WEB_URL, "Requires a running extraction model.");
    const { drawer, workflowId, legacyRequests, caseWrites } = await prepareLaunch(
      page,
      request,
      "Document assignment test",
    );
    await drawer.getByRole("button", { name: "Start the case" }).click();
    await expect(page).toHaveURL(/\/cases\/case-[^/?]+\?pipelineId=pipe-/);
    expect(caseWrites).toEqual([api("/pipelines")]);

    const url = new URL(page.url());
    const caseId = url.pathname.split("/").at(-1);
    const pipelineId = url.searchParams.get("pipelineId");
    await expect
      .poll(
        async () => {
          const response = await request.get(api(`/pipelines/${pipelineId}`));
          return (await response.json()).status;
        },
        { timeout: 120_000 },
      )
      .toBe("done");
    const run = await (await request.get(api(`/pipelines/${pipelineId}`))).json();
    const dossier = await (await request.get(api(`/cases/${caseId}`))).json();
    const uploaded = dossier.artifacts.filter(
      (artifact: { kind: string }) => artifact.kind === "source_document",
    );
    expect(run.stages[0]).toMatchObject({
      kind: "published_idp_workflow",
      workflow_id: workflowId,
      workflow_version: 1,
      documents: [
        { artifact_id: uploaded[0].id, template: { id: "statement" } },
        { artifact_id: uploaded[1].id, template: { id: "invoice" } },
      ],
    });
    expect(legacyRequests).toEqual([]);
  });

  test("authors, previews and publishes on the standalone IDP stack", async ({ page, request }) => {
    test.skip(!process.env.E2E_COMPOSE_WEB_URL, "Requires a running extraction model.");
    const legacyRequests: string[] = [];
    page.on("request", (event) => {
      if (/^\/api\/(idp\/)?v1\//.test(new URL(event.url()).pathname)) {
        legacyRequests.push(event.url());
      }
    });
    await page.goto(`${base}/workflows`);
    const nav = page.getByRole("navigation", { name: "Main" });
    await nav.getByRole("link", { name: "Cases" }).click();
    await nav.getByRole("link", { name: "Workflows" }).click();
    await page
      .getByRole("main")
      .getByRole("link", { name: /New workflow/ })
      .click();
    const dialog = page.getByRole("dialog", { name: "New workflow" });
    await dialog.getByRole("textbox", { name: "Workflow name" }).fill("Core browser authoring");
    await dialog.getByRole("textbox", { name: "First document" }).fill("Invoice");
    await dialog.getByRole("button", { name: "Create workflow" }).click();
    await page.getByRole("button", { name: "Add field" }).click();
    await page.getByRole("textbox", { name: "Name", exact: true }).fill("Invoice reference");
    await page.getByRole("button", { name: "Save draft" }).click();
    await expect(page).toHaveURL(/\/workflows\/wf-[^/]+\/edit$/);
    const workflowId = new URL(page.url()).pathname.split("/").at(-2);
    const draftPath = `${base}/api/core/v1/workflows/${workflowId}`;
    const draft = await (await request.get(draftPath)).json();
    expect(draft).toMatchObject({
      name: "Core browser authoring",
      published_version: null,
      definition: {
        documents: [{ documentType: "Invoice", schema: [{ name: "Invoice reference" }] }],
      },
    });

    await page.getByRole("button", { name: /Test & deploy/ }).click();
    const runTest = page.getByRole("button", { name: "Run draft test" });
    await expect(runTest).toBeDisabled();
    await page
      .locator('section[aria-label="Test & deploy"] input[type="file"]')
      .setInputFiles(path.join(process.cwd(), "e2e", "fixtures", "documents", "Facture.pdf"));
    await runTest.click();
    const caseLink = page.getByRole("link", { name: "Open test case" });
    await expect(caseLink).toHaveAttribute("href", /\/cases\/case-.*\?pipelineId=pipe-/);
    const href = await caseLink.getAttribute("href");
    if (!href) throw new Error("The draft test did not return its case link.");
    const pipelineId = new URL(href, base).searchParams.get("pipelineId");
    await expect
      .poll(
        async () => {
          const response = await request.get(`${base}/api/core/v1/pipelines/${pipelineId}`);
          return (await response.json()).status;
        },
        { timeout: 120_000 },
      )
      .toBe("done");
    expect((await (await request.get(draftPath)).json()).published_version).toBeNull();

    await page.getByRole("button", { name: "Publish version" }).click();
    await expect
      .poll(async () => (await (await request.get(draftPath)).json()).published_version)
      .toBe(1);
    await page.goto(`${base}/workflows`);
    await expect(page.getByRole("link", { name: "Core browser authoring" })).toBeVisible();
    expect(legacyRequests).toEqual([]);
  });
});
