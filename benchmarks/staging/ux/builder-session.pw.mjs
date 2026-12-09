// UX-501–506 (the full workflow builder, J5) and UX-A40 (a session that ends mid-form) of the UI
// test plan (docs/TEST-PLAN-UX.md). Each step notes what the app did and takes a screenshot; a
// step that fails is noted with the place it stopped. Run with the stub model on (stub.sh on).
import { expect, test } from "@playwright/test";
import {
  AUTH,
  HOST,
  keycloakLogin,
  notebook,
  path,
  RUN,
  shot,
  signIn,
  toastText,
} from "./helpers.mjs";

const note = notebook("notes-builder-session");
const WORKFLOW = `UX builder ${RUN}`;

/** Runs one step; on failure notes where it stopped and screenshots it, then fails the test. */
async function step(page, id, name, fn) {
  try {
    const observed = await fn();
    note(id, name, observed ?? null, true);
    return observed;
  } catch (error) {
    note(id, name, { stopped: String(error).split("\n")[0], at: path(page) }, false);
    await shot(page, `${id}-stopped`).catch(() => {});
    throw error;
  }
}

test.describe.configure({ mode: "serial" });

test("UX-501–506 builder: name, fields, rules, test on a sample, publish, use", async ({
  page,
}) => {
  test.setTimeout(900_000);
  await signIn(page, "tester", "/workflows/new");

  await step(page, "UX-501", "name the workflow and its first document", async () => {
    const dialog = page.getByRole("dialog", { name: "New workflow" });
    await dialog.getByRole("textbox", { name: "Workflow name" }).fill(WORKFLOW);
    await dialog.getByRole("textbox", { name: "First document" }).fill("Payslip");
    await dialog.getByRole("button", { name: "Create workflow" }).click();
    await expect(dialog).toBeHidden();
    await page.waitForURL(/\/workflows\/[^/]+\/edit/, { timeout: 30_000 }).catch(() => {});
    await shot(page, "501-named");
    return { url: path(page) };
  });

  await step(page, "UX-502", "drop a sample and add two fields", async () => {
    const chooser = page.waitForEvent("filechooser");
    await page.getByRole("button", { name: /Drop a sample of this document/ }).click();
    await (await chooser).setFiles("bulletin.png");
    await page.getByRole("button", { name: /Add the first field/ }).click();
    const names = page.getByPlaceholder("e.g. invoice_number");
    await names.last().fill("net_pay");
    await page.getByRole("button", { name: "Add field" }).first().click();
    await names.last().fill("employee_name");
    await page.waitForTimeout(2500); // autosave
    await shot(page, "502-fields");
    return {
      fields: await names.evaluateAll((els) => els.map((e) => e.value)),
      saveState: await page
        .getByText(/^(Saved|Saving|Unsaved changes)/)
        .first()
        .innerText()
        .catch(() => null),
    };
  });

  await step(page, "UX-506", "a reload keeps the draft (never lose a draft)", async () => {
    await page.reload();
    const names = page.getByPlaceholder("e.g. invoice_number");
    await expect(names.first()).toBeVisible({ timeout: 20_000 });
    const kept = await names.evaluateAll((els) => els.map((e) => e.value));
    expect(kept).toEqual(expect.arrayContaining(["net_pay", "employee_name"]));
    return { kept, sampleKept: await page.getByText("bulletin.png").count() };
  });

  await step(page, "UX-503", "rules in readable form", async () => {
    await page
      .getByRole("button", { name: /Next: Rules|2 Rules/ })
      .first()
      .click();
    const before = await page.locator("main").innerText();
    await page.getByRole("button", { name: "Add a rule" }).click();
    await page.waitForTimeout(800);
    await shot(page, "503-rules");
    return {
      emptyStateShown: before.includes("No rules yet"),
      ruleEditor: (await page.locator("main").innerText()).slice(0, 600),
    };
  });

  // An unfinished rule would block the test: remove it if the editor offers that, else note it.
  await step(page, "UX-503", "remove the unfinished rule", async () => {
    // "Remove rule" sits in the rule's "Rule actions" menu, behind a confirmation.
    await page.getByRole("button", { name: "Rule actions" }).last().click();
    await page.getByRole("menuitem", { name: "Remove rule" }).click();
    await page.getByRole("alertdialog").getByRole("button", { name: "Remove" }).click();
    await page.waitForTimeout(800);
    return {
      removedThrough: "Rule actions menu, then a confirmation",
      rulesLeft: await page.getByRole("button", { name: "Rule actions" }).count(),
    };
  });

  let testCase = null;
  await step(page, "UX-504", "test the draft on the sample before publishing", async () => {
    await page
      .getByRole("button", { name: /Next: Test & deploy|3 Test & deploy/ })
      .first()
      .click();
    await shot(page, "504-test-step");
    const run = page.getByRole("button", { name: "Run draft test" });
    // 2026-12-09: the sample dropped on the Fields step is not carried here; the test asks again.
    const sampleAskedAgain = await run.isDisabled();
    const publishBeforeTest = await page
      .getByRole("button", { name: "Publish version" })
      .isEnabled();
    if (sampleAskedAgain) {
      const chooser = page.waitForEvent("filechooser");
      await page
        .getByRole("button", { name: /Drop a file or click to choose/ })
        .first()
        .click();
      await (await chooser).setFiles("bulletin.png");
    }
    const started = Date.now();
    await run.click({ timeout: 30_000 });
    const open = page.getByRole("link", { name: "Open test case" });
    await expect(open).toBeVisible({ timeout: 60_000 });
    testCase = await open.getAttribute("href");
    return {
      sampleAskedAgain,
      publishBeforeTest,
      startedInSeconds: Math.round((Date.now() - started) / 1000),
      costShownBeforeRunning: /credit|page|cost/i.test(await page.locator("main").innerText()),
      testCase,
    };
  });

  await step(page, "UX-504", "the test case shows the extracted fields", async () => {
    const viewer = await page.context().newPage();
    await viewer.goto(testCase);
    let status = "?";
    for (let i = 0; i < 60; i++) {
      status = await viewer
        .locator("main")
        .getByText(/^(Open|In progress|Completed|Failed|Waiting Maker|Pending Maker)$/)
        .first()
        .innerText()
        .catch(() => "?");
      if (/Completed|Failed|Waiting|Pending/.test(status)) break;
      await viewer.waitForTimeout(5000);
      await viewer.reload();
    }
    await shot(viewer, "504-test-case");
    const text = await viewer.locator("main").innerText();
    await viewer.close();
    return { status, netPayShown: text.includes("net_pay"), nameShown: text.includes("employee") };
  });

  await step(page, "UX-505", "publish a version", async () => {
    await page.getByRole("button", { name: "Publish version" }).click();
    const done = page.getByText(/Version \d+ published/);
    await expect(done).toBeVisible({ timeout: 30_000 });
    await shot(page, "505-published");
    return {
      published: await done.innerText(),
      versionHistoryShown: /history|previous version|roll ?back/i.test(
        await page.locator("main").innerText(),
      ),
    };
  });

  await step(page, "UX-505", "the published workflow is offered for a new case", async () => {
    await page.goto("/cases?new=1");
    const drawer = page.getByRole("dialog");
    await expect(drawer).toBeVisible();
    const offered = await drawer.getByText(WORKFLOW).count();
    if (!offered) {
      const select = drawer.getByRole("combobox").first();
      if (await select.isVisible().catch(() => false)) await select.click();
    }
    await shot(page, "505-in-drawer");
    return { offered: offered || (await page.getByText(WORKFLOW).count()) };
  });
});

/** Fills the new-case form, ends the session, submits, and reports what the user went through. */
async function expireMidForm(page, variant, endSession) {
  await signIn(page, "tester", "/cases?new=1");
  const drawer = page.getByRole("dialog");
  await expect(drawer).toBeVisible();
  const reference = `${RUN}-${variant}`;
  await drawer.getByRole("textbox", { name: "External reference" }).fill(reference);
  await endSession(page.context());
  // The app may notice the ended session and leave the form before the user submits it.
  const submitted = await drawer
    .getByRole("button", { name: "Launch pipeline" })
    .click({ timeout: 10_000 })
    .then(() => true)
    .catch(() => false);
  await page.waitForTimeout(3000);
  const afterSubmit = {
    submitted,
    url: path(page),
    toast: await toastText(page),
    onAppSignIn: path(page).startsWith("/login"),
    onKeycloak: !new URL(page.url()).host.startsWith(HOST),
  };
  await shot(page, `A40-${variant}-after-submit`);
  let passwordAsked = afterSubmit.onKeycloak;
  if (afterSubmit.onAppSignIn) {
    await page.getByRole("button", { name: /^(Continue|Continuer)/ }).click();
    // With Keycloak's session alive, Continue signs straight back in; otherwise Keycloak asks.
    await page.waitForURL((u) => u.host === AUTH || !u.pathname.startsWith("/login"), {
      timeout: 30_000,
    });
    passwordAsked = new URL(page.url()).host === AUTH;
  }
  if (passwordAsked) await keycloakLogin(page, "tester");
  await page.waitForURL((u) => u.host === HOST && !u.pathname.startsWith("/login"), {
    timeout: 60_000,
  });
  await page.waitForTimeout(2000);
  const back = {
    url: path(page),
    drawerOpen: await page
      .getByRole("dialog")
      .isVisible()
      .catch(() => false),
    referenceKept: await page
      .getByRole("textbox", { name: "External reference" })
      .inputValue()
      .then((v) => v === reference)
      .catch(() => false),
  };
  await shot(page, `A40-${variant}-back`);
  return { afterSubmit, passwordAsked, back };
}

test("UX-A40 the app session ends mid-form, Keycloak's is still alive", async ({ page }) => {
  await step(page, "UX-A40", "app cookies cleared, SSO alive", () =>
    expireMidForm(page, "sso-alive", async (context) => {
      const cookies = await context.cookies();
      await context.clearCookies();
      await context.addCookies(cookies.filter((c) => !c.domain.endsWith(HOST)));
    }),
  );
});

test("UX-A40 both sessions end mid-form", async ({ page }) => {
  await step(page, "UX-A40", "every cookie cleared", () =>
    expireMidForm(page, "all-gone", (context) => context.clearCookies()),
  );
});
