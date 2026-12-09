// Persona journeys of the UI test plan (docs/TEST-PLAN-UX.md). Each step records what the app did, so
// a run reads as "ideal vs today"; soft expectations mark the ideal without stopping the journey.
import fs from "node:fs";
import { expect, test } from "@playwright/test";

const HOST = process.env.APP_HOST;
const AUTH = process.env.AUTH_HOST;
const RUN = `ux-${Date.now()}`;
const notes = [];
fs.mkdirSync("/out/flows", { recursive: true });

function note(id, step, observed, ok) {
  notes.push({ id, step, observed, ok });
  fs.writeFileSync("/out/flows/notes.json", JSON.stringify(notes, null, 1));
}

function credentials(name) {
  if (name === "tester") return { email: `tester@${HOST}`, password: process.env.UI_PW };
  return { email: `ux-${name}@${HOST}`, password: fs.readFileSync(`/ux/${name}`, "utf8").trim() };
}

async function signIn(page, name, next = "/hub") {
  const { email, password } = credentials(name);
  await page.goto(`/login?callbackUrl=${encodeURIComponent(next)}`);
  await page.getByRole("button", { name: /^(Continue|Continuer)/ }).click();
  await page.waitForURL((u) => u.host === AUTH);
  await page.locator("#username").fill(email);
  await page.locator("#password").fill(password);
  await page.locator("#kc-login").click();
  await page.waitForURL((u) => u.host === HOST, { timeout: 60_000 });
}

async function toastText(page) {
  const toast = page
    .locator("[role=status], [role=alert], [data-sonner-toast], [data-toast]")
    .last();
  return toast
    .isVisible()
    .then((v) => (v ? toast.innerText() : null))
    .catch(() => null);
}

async function shot(page, name) {
  await page.screenshot({ path: `/out/flows/${name}.png`, fullPage: true });
}

test.describe.configure({ mode: "serial" });
let caseUrl = null;

test("UX-104 deep link survives sign-in", async ({ page }) => {
  await page.goto("/cases?status=waiting_checker");
  const login = page.url();
  await signIn(page, "tester", "/cases?status=waiting_checker");
  note(
    "UX-104",
    "deep link after sign-in",
    {
      login: new URL(login).pathname + new URL(login).search,
      landed: new URL(page.url()).pathname + new URL(page.url()).search,
    },
    page.url().includes("/cases?status=waiting_checker"),
  );
});

test("UX-203/204 operator launches a case and watches it", async ({ page }) => {
  await signIn(page, "tester", "/cases");
  const xss = `${RUN} <img src=x onerror="window.__xss=1">`;
  await page.getByRole("button", { name: /New pipeline/ }).click();
  const drawer = page.getByRole("dialog");
  await expect(drawer).toBeVisible();
  const prefilled = await drawer
    .getByRole("textbox", { name: "Field path" })
    .inputValue()
    .catch(() => null);
  note(
    "UX-203",
    "initial fields prefilled in a new case",
    {
      fieldPath: prefilled,
      value: await drawer
        .getByRole("textbox", { name: "Field value" })
        .inputValue()
        .catch(() => null),
    },
    !prefilled,
  );
  await drawer.getByRole("textbox", { name: "External reference" }).fill(xss);
  // Launch with nothing chosen: does it say what is missing, next to the field?
  await drawer.getByRole("button", { name: "Launch pipeline" }).click();
  await page.waitForTimeout(800);
  const errorsShown = await drawer
    .locator("[aria-invalid=true], [role=alert], .text-destructive, [data-invalid]")
    .allInnerTexts()
    .catch(() => []);
  note(
    "UX-203",
    "launch with no document",
    { errorsShown: errorsShown.slice(0, 4), toast: await toastText(page) },
    errorsShown.length > 0,
  );
  await shot(page, "203-empty-launch");
  const chooser = page.waitForEvent("filechooser");
  await drawer.getByRole("button", { name: /Choose documents/ }).click();
  await (await chooser).setFiles("bulletin.png");
  await drawer.getByRole("checkbox", { name: /Fraud Pre-Check/ }).uncheck();
  await drawer.getByRole("checkbox", { name: /Fraud Post-Verify/ }).uncheck();
  await shot(page, "203-filled");
  const launchedAt = Date.now();
  await drawer.getByRole("button", { name: "Launch pipeline" }).click();
  await page.waitForTimeout(1500);
  note(
    "UX-203",
    "after launch",
    { url: new URL(page.url()).pathname, toast: await toastText(page) },
    true,
  );
  // Find the case in the list by its reference (search), then open it.
  if (!page.url().includes("/cases/case-")) {
    await page.goto("/cases");
    await page
      .getByRole("searchbox")
      .or(page.getByPlaceholder(/Search reference/))
      .first()
      .fill(RUN);
    await page.waitForTimeout(1500);
    await page.getByText(RUN).first().click();
  }
  await page.waitForURL(/\/cases\/case-/);
  caseUrl = new URL(page.url()).pathname;
  const seen = [];
  for (let i = 0; i < 40; i++) {
    const status = (
      await page
        .locator("main")
        .getByText(
          /^(Open|In progress|Waiting maker|Waiting checker|Pending Maker|Waiting Checker|Approved|Rejected|Failed|Cancelled|Queued)$/i,
        )
        .first()
        .innerText()
        .catch(() => "?")
    ).trim();
    if (seen.at(-1)?.status !== status)
      seen.push({ s: Math.round((Date.now() - launchedAt) / 1000), status });
    if (/waiting|pending|approved|rejected|failed/i.test(status)) break;
    await page.waitForTimeout(3000);
  }
  note("UX-204", "status as the operator sees it, without reloading", seen, seen.length > 1);
  note(
    "UX-H02",
    "reference with an HTML payload",
    {
      executed: await page.evaluate(() => window.__xss === 1),
      shownAsText: await page.getByText("<img src=x", { exact: false }).count(),
    },
    !(await page.evaluate(() => window.__xss === 1)),
  );
  const fields = await page
    .locator("main")
    .getByText(/fields?$/)
    .first()
    .innerText()
    .catch(() => null);
  note(
    "UX-205",
    "extracted fields visible on the case",
    { fieldsLabel: fields },
    fields && !fields.startsWith("0"),
  );
  await shot(page, "204-case");
});

test("UX-302..306 Maker then Checker on the same case", async ({ page, browser }) => {
  test.skip(!caseUrl, "no case from the previous step");
  await signIn(page, "tester", caseUrl);
  await page.waitForTimeout(1500);
  await shot(page, "300-maker-view");
  const makerTab = page.getByRole("tab", { name: "Maker Review" });
  note(
    "UX-302",
    "Maker review tab present",
    { visible: await makerTab.isVisible().catch(() => false) },
    true,
  );
  if (await makerTab.isVisible().catch(() => false)) await makerTab.click();
  const submit = page.getByRole("button", { name: "Submit to Checker" });
  if (await submit.isVisible().catch(() => false)) {
    const field = page.getByRole("combobox", { name: /Field path/ }).first();
    if (await field.isVisible().catch(() => false)) {
      await field.click();
      await page
        .getByRole("option")
        .first()
        .click()
        .catch(() => {});
      await page
        .getByRole("textbox", { name: /New value/ })
        .first()
        .fill("9999.99")
        .catch(() => {});
      await page
        .getByRole("textbox", { name: /override reason/i })
        .first()
        .fill("Corrected from the original payslip")
        .catch(() => {});
      await page
        .getByRole("button", { name: /Stage override/ })
        .click()
        .catch(() => {});
    }
    await page
      .getByRole("textbox", { name: /Maker handoff note/ })
      .fill("Checked against the document")
      .catch(() => {});
    await submit.click();
    await page.waitForTimeout(1500);
    note("UX-304", "Maker submits", { toast: await toastText(page) }, true);
  } else {
    note(
      "UX-302",
      "no Submit to Checker button for the Maker",
      { buttons: await page.getByRole("button").allInnerTexts() },
      false,
    );
  }
  await shot(page, "301-maker-submitted");
  // The Maker cannot decide: the Checker tab must explain why.
  const checkerTab = page.getByRole("tab", { name: "Checker Decision" });
  if (await checkerTab.isVisible().catch(() => false)) {
    await checkerTab.click();
    const blocked = await page
      .getByText(/Segregation of duties/)
      .isVisible()
      .catch(() => false);
    const approveEnabled = await page
      .getByRole("button", { name: "Approve" })
      .isEnabled()
      .catch(() => false);
    note(
      "UX-303",
      "Maker on the Checker tab",
      { explained: blocked, approveEnabled },
      blocked && !approveEnabled,
    );
  }
  const context = await browser.newContext();
  const checker = await context.newPage();
  await signIn(checker, "checker", "/cases");
  const queue = await checker.locator("main").innerText();
  note(
    "UX-301",
    "Checker's first screen",
    { mentionsWaiting: /Waiting Checker\s*\d+/.test(queue) },
    true,
  );
  await checker.goto(caseUrl);
  await checker.waitForTimeout(1500);
  await shot(checker, "302-checker-view");
  const tab = checker.getByRole("tab", { name: "Checker Decision" });
  if (await tab.isVisible().catch(() => false)) await tab.click();
  const diff = await checker.getByText(/9999\.99/).count();
  note("UX-302", "Checker sees the Maker's change", { overrideShown: diff > 0 }, diff > 0);
  await checker
    .getByRole("button", { name: "Reject" })
    .click()
    .catch(() => {});
  await checker.waitForTimeout(600);
  const noteRequired = await checker
    .getByText(/note/i)
    .filter({ hasText: /required|requis/i })
    .count();
  note(
    "UX-304",
    "Reject without a note",
    { messageShown: noteRequired > 0, toast: await toastText(checker) },
    noteRequired > 0,
  );
  await checker.keyboard.press("Escape");
  await checker
    .getByRole("textbox", { name: /Checker decision note/ })
    .fill("Matches the document")
    .catch(() => {});
  await checker
    .getByRole("button", { name: "Approve" })
    .click()
    .catch(() => {});
  const confirm = checker.getByRole("alertdialog").or(checker.getByRole("dialog"));
  if (await confirm.isVisible().catch(() => false)) {
    note(
      "UX-306",
      "approve confirmation text",
      { text: (await confirm.innerText()).slice(0, 300) },
      true,
    );
    await confirm
      .getByRole("button", { name: /Approve|Confirm/ })
      .last()
      .click();
  }
  await checker.waitForTimeout(2000);
  note(
    "UX-306",
    "after approval",
    {
      toast: await toastText(checker),
      receipt: await checker
        .getByText("Immutable decision receipt")
        .isVisible()
        .catch(() => false),
    },
    true,
  );
  await shot(checker, "306-receipt");
  await context.close();
});

test("UX-804 viewer: actions it cannot take", async ({ page }) => {
  await signIn(page, "viewer", "/cases");
  for (const name of [/New pipeline/, /Verify audit chain/]) {
    const button = page.getByRole("button", { name }).first();
    const visible = await button.isVisible().catch(() => false);
    let after = null;
    if (visible) {
      await button.click();
      await page.waitForTimeout(1500);
      after = {
        toast: await toastText(page),
        dialog: await page
          .getByRole("dialog")
          .isVisible()
          .catch(() => false),
      };
      await shot(page, `804-viewer-${String(name).replace(/\W/g, "")}`);
      await page.keyboard.press("Escape");
    }
    note("UX-804", `viewer sees ${name}`, { visible, after }, !visible);
  }
});

test("UX-H01 another company's case by URL", async ({ page }) => {
  test.skip(!caseUrl, "no case");
  await signIn(page, "other", caseUrl);
  await page.waitForTimeout(1500);
  const text = await page
    .locator("main")
    .innerText()
    .catch(() => "");
  note(
    "UX-H01",
    "operator of account B opens A's case",
    {
      path: new URL(page.url()).pathname,
      leaks: text.includes(RUN),
      heading: await page
        .locator("h1")
        .first()
        .innerText()
        .catch(() => null),
    },
    !text.includes(RUN),
  );
  await shot(page, "H01-other-account");
});

test("UX-208 keyboard on the case list", async ({ page }) => {
  await signIn(page, "tester", "/cases");
  await page.keyboard.press("j");
  await page.keyboard.press("j");
  await page.keyboard.press("Enter");
  await page.waitForTimeout(1500);
  note(
    "UX-208",
    "j j Enter opens a case",
    { url: new URL(page.url()).pathname },
    page.url().includes("/cases/case-"),
  );
  await page.goto("/cases");
  let tabs = 0;
  for (; tabs < 40; tabs++) {
    await page.keyboard.press("Tab");
    const focus = await page.evaluate(
      () => document.activeElement?.closest("tr,[role=row],a")?.textContent?.slice(0, 40) ?? null,
    );
    if (focus && /case-|smoke|hostile|ux-/.test(focus)) break;
  }
  note("UX-A02", "Tab presses from page start to the first case row", { tabs }, tabs < 15);
});

test("UX-A20 phone layout", async ({ browser }) => {
  const context = await browser.newContext({
    viewport: { width: 390, height: 844 },
    isMobile: true,
    hasTouch: true,
  });
  const page = await context.newPage();
  await signIn(page, "tester", "/hub");
  for (const path of ["/hub", "/cases", caseUrl, "/fraud", "/settings"].filter(Boolean)) {
    await page.goto(path);
    await page.waitForTimeout(1200);
    const overflow = await page.evaluate(
      () => document.documentElement.scrollWidth - window.innerWidth,
    );
    note(
      "UX-A20",
      `390 px ${path.replace(/case-\w+/, "<id>")}`,
      { horizontalOverflowPx: overflow },
      overflow <= 0,
    );
    await shot(page, `A20${path.replace(/\W+/g, "_").slice(0, 30)}`);
  }
  await context.close();
});
