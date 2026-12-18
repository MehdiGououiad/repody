import path from "node:path";
import { expect, type Page, test } from "@playwright/test";

import { WEB_URL } from "../helpers/env";
import { loseNextResponse } from "../helpers/ui";

const base = process.env.E2E_COMPOSE_WEB_URL ?? WEB_URL;
const fraudOnly = process.env.E2E_COMPOSE_MODE === "fraud";

test.skip(process.env.E2E_COMPOSE_MODE === "idp", "Requires the Fraud Compose worker.");

const invoiceName = "Facture RETOUCHE remplie AVEC TVA.png";
const invoice = path.join(process.cwd(), "e2e", "fixtures", "documents", invoiceName);
const maker = "maker@local";
const checker = "checker@local";

async function selectReviewActor(page: Page, actor: string) {
  await page.getByRole("button", { name: /Dev mode: simulate actor identity/ }).click();
  await page.getByRole("button", { name: actor, exact: true }).click();
}

test("recovers a committed scan after both responses disappear and the tab reloads", async ({
  page,
}) => {
  const path = "/api/core/v1/fraud/scans";
  const scan = page.getByRole("dialog", { name: "Check a document" });
  const retry = scan.getByRole("button", { name: "Retry this check" });
  const responses: string[] = [];
  page.on("response", async (response) => {
    if (
      new URL(response.url()).pathname === path &&
      response.request().method() === "POST" &&
      response.ok()
    ) {
      responses.push((await response.json()).id);
    }
  });
  async function submitInvoice(recovering = false) {
    await page
      .getByRole("button", { name: /Check a document/ })
      .first()
      .click();
    await scan.locator('input[type="file"]').setInputFiles(invoice);
    if (!recovering) await scan.getByRole("button", { name: "Check the document" }).click();
  }
  await page.goto(`${base}/fraud`);
  await loseNextResponse(page, path, 2);
  await submitInvoice();
  await expect(retry).toBeVisible();
  await expect.poll(() => responses.length).toBe(2);
  await page.reload();
  await submitInvoice(true);
  await expect(retry).toBeVisible();
  expect(responses).toHaveLength(2);
  await retry.click();
  await expect(page).toHaveURL(/\/fraud\/frd[_-][^/?#]+$/);
  await expect.poll(() => responses.length).toBe(3);
  expect(responses[0]).toBeTruthy();
  expect(new Set(responses).size).toBe(1);
});

test("restores an accepted scan after the tab reloads without uploading again", async ({
  page,
}) => {
  const path = "/api/core/v1/fraud/scans";
  const scan = page.getByRole("dialog", { name: "Check a document" });
  const posts: string[] = [];
  page.on("request", (request) => {
    if (new URL(request.url()).pathname === path && request.method() === "POST") {
      posts.push(request.url());
    }
  });

  let holdPolls = true;
  await page.route(`${base}${path}/*`, async (route) => {
    if (holdPolls && route.request().method() === "GET") {
      const id = new URL(route.request().url()).pathname.split("/").at(-1) ?? "";
      await route.fulfill({ json: { id, status: "running", analysis_id: null, error: null } });
      return;
    }
    await route.continue();
  });

  await page.goto(`${base}/fraud`);
  await page
    .getByRole("button", { name: /Check a document/ })
    .first()
    .click();
  await scan.locator('input[type="file"]').setInputFiles(invoice);
  const accepted = page.waitForResponse(
    (response) =>
      new URL(response.url()).pathname === path &&
      response.request().method() === "POST" &&
      response.status() === 202,
  );
  await scan.getByRole("button", { name: "Check the document" }).click();
  const { id } = await (await accepted).json();
  const activeScans = () =>
    page.evaluate(() =>
      Object.keys(sessionStorage)
        .filter(
          (key) => key === "repody.activeFraudScan" || key.endsWith(":repody.activeFraudScan"),
        )
        .map((key) => sessionStorage.getItem(key)),
    );
  await expect(scan.getByRole("button", { name: "Checking…" })).toBeVisible();
  await expect.poll(activeScans).toEqual([id]);

  holdPolls = false;
  await page.reload();
  await page
    .getByRole("button", { name: /Check a document/ })
    .first()
    .click();
  await expect(page).toHaveURL(/\/fraud\/frd[_-][^/?#]+$/);
  await expect.poll(activeScans).toEqual([]);
  expect(posts).toHaveLength(1);
});

test("runs a Fraud scan in Compose and verifies Four-Eyes when both modules are enabled", async ({
  page,
  browser,
  request,
}) => {
  test.skip(!process.env.E2E_COMPOSE_WEB_URL, "Requires the dev actor switcher.");
  const core = `${base}/api/core/v1`;
  await page.goto(`${base}/`);
  if (fraudOnly) {
    await expect(page).toHaveURL(/\/fraud$/);
    const nav = page.getByRole("navigation", { name: "Main" });
    await expect(nav.getByRole("link", { name: "Fraud Shield" })).toBeVisible();
    await expect(nav.getByRole("link", { name: /Workflows|Cases/ })).toHaveCount(0);
    await expect(page.getByRole("button", { name: "Workspace" })).toHaveCount(0);
  } else {
    await expect(page).toHaveURL(/\/hub$/);
    await expect(page.getByRole("heading", { name: "Overview" })).toBeVisible();
    await page.goto(`${base}/fraud`);
  }

  await page
    .getByRole("button", { name: /Check a document/ })
    .first()
    .click();
  const scan = page.getByRole("dialog", { name: "Check a document" });
  await scan.locator('input[type="file"]').setInputFiles(invoice);
  await expect(scan.getByText(invoiceName, { exact: true })).toBeVisible();
  await scan.getByRole("button", { name: /Check the document/ }).click();

  await expect(page).toHaveURL(/\/fraud\/frd[_-][^/?#]+$/);
  await expect.poll(() => page.title()).toContain(invoiceName);
  await expect(page.getByRole("meter", { name: "Risk score" })).toBeVisible();
  await expect(page.getByText("IMAGE_METADATA_ONLY", { exact: true })).toBeVisible();
  await expect(page.getByText("A person must look", { exact: true })).toHaveCount(0);
  const viewer = page.getByRole("toolbar", { name: "Document controls" });
  await viewer.getByRole("button", { name: "Zoom in" }).click();
  await viewer.getByRole("button", { name: "Reset zoom" }).click();

  if (fraudOnly) {
    await expect(page.getByRole("link", { name: /Create a case/ })).toHaveCount(0);
    await page.goto(`${base}/fraud`);
    await expect(page.getByText(invoiceName, { exact: true }).first()).toBeVisible();
    return;
  }

  const analysisId = new URL(page.url()).pathname.split("/").at(-1);
  await page.getByRole("link", { name: /Create a case/ }).click();
  await expect(page).toHaveURL(/\/cases\?new=1&fraudAnalysisId=frd[_-]/);
  const launch = page.getByRole("dialog", { name: "New case" });
  await launch.getByLabel("Your reference").fill("Browser Four-Eyes review");
  await launch.getByRole("button", { name: "Add field" }).click();
  await launch.getByLabel("Field name").last().fill("invoice.total");
  await launch.getByLabel("Field value").last().fill("1000.00");
  await launch.getByRole("button", { name: "Start the case" }).click();

  await expect(page).toHaveURL(/\/cases\/case-[^/?]+\?pipelineId=pipe-[^&]+$/);
  await expect(page).toHaveTitle(/^Browser Four-Eyes review/);
  const caseUrl = new URL(page.url());
  const caseId = caseUrl.pathname.split("/").at(-1);
  const pipelineUrl = `${core}/pipelines/${caseUrl.searchParams.get("pipelineId")}`;
  const readRun = async () => {
    const response = await request.get(pipelineUrl);
    await expect(response).toBeOK();
    return response.json();
  };
  const status = async () => (await readRun()).status;
  await expect.poll(status).toBe("waiting_approval");
  const run = await readRun();
  expect(run.case_id).toBe(caseId);
  const approvalUrl = `${core}/approvals/${encodeURIComponent(run.latest_approval_id)}`;
  const pending = await request.get(approvalUrl);
  await expect(pending).toBeOK();
  expect(await pending.json()).toMatchObject({ payload_snapshot: { fraudAnalysisId: analysisId } });

  await selectReviewActor(page, maker);
  await page.getByRole("textbox", { name: "Invoice · total" }).fill("1050.00");
  await page.keyboard.press("Enter");
  await page.getByRole("button", { name: "Corrections to send (1)" }).click();
  await page
    .getByLabel("Why Invoice · total is corrected")
    .fill("Verified against signed contract");
  await page.getByRole("button", { name: "Send for approval" }).click();
  await expect(page.getByText(/so someone else must decide/i).first()).toBeVisible();
  const approve = page.getByRole("button", { name: "Approve", exact: true });
  await expect(approve).toBeDisabled();
  await expect(approve).toHaveAccessibleDescription(/so someone else must decide/i);
  await approve.focus();
  await expect(approve).toBeFocused();

  const made = await request.get(approvalUrl);
  await expect(made).toBeOK();
  const submitted = await made.json();
  expect(submitted).toMatchObject({ status: "waiting_checker", maker_sub: maker });
  const selfCheck = await request.post(`${approvalUrl}/check`, {
    headers: { "X-Dev-User": maker },
    data: { decision: "approved", expected_updated_at: submitted.updated_at },
  });
  expect(selfCheck.status()).toBe(403);
  expect(await status()).toBe("waiting_approval");

  const checkerContext = await browser.newContext({
    locale: "en-US",
    extraHTTPHeaders: { "Accept-Language": "en-US" },
  });
  try {
    const reviewer = await checkerContext.newPage();
    await reviewer.goto(caseUrl.href);
    await selectReviewActor(reviewer, checker);
    await reviewer.getByLabel("Decision note").fill("Verified the contract and total.");
    await reviewer.getByRole("button", { name: "Approve", exact: true }).click();
    await reviewer
      .getByRole("alertdialog")
      .getByRole("button", { name: "Approve", exact: true })
      .click();
    await expect(reviewer.getByText("Decision receipt")).toBeVisible();
    await reviewer.getByRole("tab", { name: "History" }).click();
    await expect(reviewer.getByText("approval.maker_submitted")).toBeVisible();
    await expect(reviewer.getByText("approval.checker_decided")).toBeVisible();
  } finally {
    await checkerContext.close();
  }

  await expect.poll(status).toBe("done");
  const decided = await request.get(approvalUrl);
  await expect(decided).toBeOK();
  expect(await decided.json()).toMatchObject({
    status: "approved",
    maker_sub: maker,
    checker_sub: checker,
    overrides: [{ field_path: "invoice.total", after_value: 1050 }],
  });

  const audit = await request.get(`${core}/audit-events/verify`);
  await expect(audit).toBeOK();
  expect(await audit.json()).toMatchObject({ valid: true, first_broken_id: null });
});
