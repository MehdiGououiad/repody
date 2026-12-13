import { createHash } from "node:crypto";
import { readFile } from "node:fs/promises";
import { join } from "node:path";
import { expect, type Page, test } from "@playwright/test";
import { API, apiAuthHeaders } from "../helpers/api";
import {
  createWorkflow,
  dropWorkflow,
  open,
  openBuilder,
  type TempWorkflow,
  watchErrors,
} from "../helpers/ui";

async function fetchWorkflow(page: Page, id: string) {
  const response = await page.request.get(`${API}/v1/workflows/${encodeURIComponent(id)}`, {
    headers: apiAuthHeaders(),
  });
  return response.json();
}

function waitForDraftSave(page: Page, id: string) {
  return page.waitForResponse(
    (response) =>
      response.request().method() === "PUT" && response.url().endsWith(`/workflows/${id}/draft`),
  );
}

test.describe("Core Workflows", () => {
  let workflow: TempWorkflow;
  test.beforeEach(async ({ request }) => {
    workflow = await createWorkflow(request);
  });
  test.afterEach(async ({ request }) => {
    await dropWorkflow(request, workflow.id);
  });

  test("C creates a Core workflow and Ctrl+S persists it", async ({ page }) => {
    const watch = watchErrors(page);
    await open(page, "/workflows");
    await page.keyboard.press("c");
    await expect(page).toHaveURL(/\/workflows\/new$/);
    await expect(page).toHaveTitle(/^New workflow/);
    const start = page.getByRole("dialog", { name: "New workflow" });
    const title = `QA new ${Date.now()}`;
    await start.getByRole("textbox", { name: "Workflow name" }).fill(title);
    await start.getByRole("textbox", { name: "First document" }).fill("Invoice");
    await start.getByRole("button", { name: "Create workflow" }).click();
    await expect(start).toBeHidden();
    await page.keyboard.press("Control+s");
    await expect(page).toHaveURL(/\/workflows\/[^/]+\/edit$/);
    const id = page.url().split("/").at(-2) ?? "";
    expect((await fetchWorkflow(page, id)).name).toBe(title);
    await page.request.delete(`${API}/v1/workflows/${encodeURIComponent(id)}`, {
      headers: apiAuthHeaders(),
    });
    watch.expectNoErrors();
  });

  test("builder saves fields and publishes a version in Core", async ({ page }) => {
    const watch = watchErrors(page);
    await openBuilder(page, workflow.id);
    await expect.poll(() => page.title()).toContain(workflow.name);
    await expect(page.getByRole("heading", { level: 1, name: workflow.name })).toBeVisible();
    await page.getByRole("button", { name: "Add field" }).click();
    const fields = page.getByRole("region", { name: "Invoice" }).getByRole("listitem");
    const added = fields.last();
    await added.getByRole("textbox", { name: "Name" }).fill("due_date");
    const draftSave = waitForDraftSave(page, workflow.id);
    await page.keyboard.press("Control+s");
    expect((await draftSave).ok()).toBe(true);
    await expect(page.getByText("Saved", { exact: true })).toBeVisible();
    const draft = await fetchWorkflow(page, workflow.id);
    expect(draft.definition.documents[0].schema).toContainEqual(
      expect.objectContaining({ name: "due_date" }),
    );

    await page
      .getByRole("toolbar", { name: "Steps" })
      .getByRole("button", { name: /Test & deploy/ })
      .click();
    const publish = page.getByRole("button", { name: "Publish version" });
    await expect(publish).toHaveAccessibleDescription(/You can publish without a test/);
    await publish.click();
    await expect(page.getByText(/Version 1 published/).first()).toBeVisible();
    const saved = await fetchWorkflow(page, workflow.id);
    expect(saved.published_version).toBe(1);
    expect(saved.revision).toBe(draft.revision);
    watch.expectNoErrors();
  });

  test("retry opens the original unpublished preview after losing its response", async ({
    page,
  }) => {
    test.skip(
      !process.env.CI && !process.env.E2E_COMPOSE_WEB_URL,
      "Requires an isolated launch environment.",
    );
    await openBuilder(page, workflow.id);
    const [picker] = await Promise.all([
      page.waitForEvent("filechooser"),
      page.getByRole("button", { name: /Drop a sample of this document/ }).click(),
    ]);
    const sample = join("e2e", "fixtures", "documents", "commercial-invoice.png");
    await picker.setFiles(sample);
    await page
      .getByRole("toolbar", { name: "Steps" })
      .getByRole("button", { name: /Test & deploy/ })
      .click();

    // Let Chromium send the file bytes. Drop only the first accepted response at the app boundary.
    await page.evaluate(() => {
      const send = window.fetch;
      window.fetch = async (input, init) => {
        const response = await send.call(window, input, init);
        if (new URL(response.url).pathname === "/api/core/v1/pipelines") {
          window.fetch = send;
          if (response.status === 202) {
            await response.arrayBuffer();
            throw new TypeError("Simulated lost preview response");
          }
        }
        return response;
      };
    });
    const [response] = await Promise.all([
      page.waitForResponse("**/api/core/v1/pipelines"),
      page.getByRole("button", { name: "Run draft test" }).click(),
    ]);
    expect(response.status()).toBe(202);
    const original = await response.json();
    const retry = page.getByRole("button", { name: "Retry draft test" });
    await expect(retry).toBeVisible();
    await retry.click();
    const link = page.getByRole("link", { name: "Open test case" });
    await expect(link).toHaveAttribute(
      "href",
      `/cases/${original.case_id}?pipelineId=${original.id}`,
    );
    const [opened] = await Promise.all([page.context().waitForEvent("page"), link.click()]);
    await expect(opened).toHaveTitle(/Workflow test/);
    await expect(
      opened.getByRole("heading", { name: `Workflow test — ${workflow.name}` }),
    ).toBeVisible();
    await opened.close();
    const dossier = await page.request.get(`/api/core/v1/cases/${original.case_id}`);
    await expect(dossier).toBeOK();
    const bytes = await readFile(sample);
    expect((await dossier.json()).artifacts).toContainEqual(
      expect.objectContaining({
        kind: "source_document",
        byte_size: bytes.length,
        sha256: createHash("sha256").update(bytes).digest("hex"),
      }),
    );
    expect((await fetchWorkflow(page, workflow.id)).published_version).toBeNull();
  });

  test("builder reuses samples and explains disabled draft actions", async ({ page }) => {
    await page.clock.install();
    await openBuilder(page, workflow.id);
    const saves: string[] = [];
    page.on("request", (request) => {
      if (request.method() === "PUT" && request.url().endsWith(`/workflows/${workflow.id}/draft`)) {
        saves.push(request.url());
      }
    });
    const steps = page.getByRole("toolbar", { name: "Steps" });
    const testStep = steps.getByRole("button", { name: /Test & deploy/ });
    const runTest = page.getByRole("button", { name: "Run draft test" });

    await testStep.click();
    await expect(runTest).toBeDisabled();
    await expect(runTest).toHaveAccessibleDescription(
      "Add a sample for each document type to run the test.",
    );

    await steps.getByRole("button", { name: "Fields" }).click();
    const sample = "commercial-invoice.png";
    const [picker] = await Promise.all([
      page.waitForEvent("filechooser"),
      page.getByRole("button", { name: /Drop a sample of this document/ }).click(),
    ]);
    await picker.setFiles(join("e2e", "fixtures", "documents", sample));
    await expect(page.getByRole("img", { name: sample })).toBeVisible();

    await steps.getByRole("button", { name: "Rules" }).click();
    await page.getByRole("button", { name: "Add a rule" }).click();
    await page.getByRole("textbox", { name: /Rule name/ }).fill("Check invoice total");

    await testStep.click();
    await expect(page.getByText(sample, { exact: true })).toBeVisible();
    await expect(runTest).toBeEnabled();
    const publish = page.getByRole("button", { name: "Publish version" });
    await expect(publish).toBeDisabled();
    await expect(publish).toHaveAccessibleDescription(
      "Complete the conditions in “Check invoice total” before publishing.",
    );
    await page.clock.fastForward(3000);
    await page.getByRole("textbox", { name: "Workflow name" }).fill("Invoice draft");
    const saved = waitForDraftSave(page, workflow.id);
    await page.clock.fastForward(3000);
    expect((await saved).ok()).toBe(true);
    expect(saves).toHaveLength(1);
    const draft = await fetchWorkflow(page, workflow.id);
    expect(draft.name).toBe("Invoice draft");
    expect(draft.definition.rules).toEqual([]);
  });
});
