import { expect, test } from "@playwright/test";
import { loginViaKeycloak } from "../helpers/auth";
import { KEYCLOAK_ADMIN, WEB_URL } from "../helpers/env";
import { watchErrors } from "../helpers/ui";

test.use({ trace: "off", screenshot: "off", video: "off" });

async function coreAdminEnabled(): Promise<boolean> {
  try {
    const response = await fetch(`${WEB_URL}/api/core/v1/healthz`, {
      signal: AbortSignal.timeout(5_000),
    });
    if (!response.ok) return false;
    const status = (await response.json()) as { oidc_enabled?: boolean };
    return status.oidc_enabled === true;
  } catch {
    return false;
  }
}

test.beforeEach(async () => {
  const enabled = await coreAdminEnabled();
  if (process.env.E2E_CORE_ADMIN_REQUIRED === "1") expect(enabled).toBe(true);
  else test.skip(!enabled, "Requires Core with Keycloak");
});

test("a platform admin creates a client, invites a user and gives it credits", async ({
  browser,
}) => {
  const context = await browser.newContext({
    baseURL: WEB_URL,
    storageState: { cookies: [], origins: [] },
  });
  const page = await context.newPage();
  const slug = `e2e-${Date.now().toString(36)}`;
  const account = `client-${slug}`;
  try {
    await loginViaKeycloak(page, "/admin", KEYCLOAK_ADMIN);
    const watch = watchErrors(page);
    await page.goto("/admin");
    await expect(page.getByRole("heading", { name: "Admin" })).toBeVisible();
    await expect(page.getByRole("link", { name: "Admin", exact: true }).first()).toBeVisible();

    const create = page.getByRole("button", { name: "New client" });
    await expect(create).toBeEnabled();
    await create.focus();
    await create.press("Enter");
    await expect(page.getByRole("dialog", { name: "New client" })).toBeVisible();
    await page.keyboard.press("Escape");
    await expect(page.getByRole("dialog", { name: "New client" })).toBeHidden();
    await expect(create).toBeFocused();
    await create.click();
    await page.getByRole("textbox", { name: "Name" }).fill(slug);
    await page.getByRole("button", { name: "Create", exact: true }).click();
    await expect(page.getByText(`${account} created`)).toBeVisible();

    await page.getByRole("link", { name: account }).click();
    await expect(page).toHaveURL(new RegExp(`/admin/clients/${account}$`));

    await page.getByRole("button", { name: "Invite user" }).click();
    await page.getByRole("textbox", { name: "Email" }).fill(`user@${slug}.test`);
    await page.getByRole("textbox", { name: "First name" }).fill("Test");
    await page.getByRole("textbox", { name: "Last name" }).fill("Member");
    await page.getByRole("button", { name: "Invite", exact: true }).click();
    const password = page.getByRole("dialog", { name: /Temporary password/ });
    await expect(password).toBeVisible();
    expect(
      await password.locator("code").evaluate((node) => (node.textContent?.length ?? 0) >= 12),
    ).toBe(true);
    await password.getByRole("button", { name: "Done" }).click();
    await expect(page.getByRole("cell", { name: `user@${slug}.test`, exact: true })).toBeVisible();

    await page.getByRole("button", { name: "Give credits" }).click();
    await page.getByRole("textbox", { name: "Note" }).fill("e2e trial");
    await page.getByRole("button", { name: "Give", exact: true }).click();
    await expect(page.getByText(`200 credits given to ${account}`)).toBeVisible();
    await expect(
      page.getByText("Available", { exact: true }).locator("..").getByText("200"),
    ).toBeVisible();

    await expect(page.getByText("Credits granted")).toBeVisible();
    await expect(page.getByText("User invited")).toBeVisible();
    const member = page.getByRole("row").filter({ hasText: `user@${slug}.test` });
    await member.getByRole("button", { name: `Actions for user@${slug}.test` }).click();
    await page.getByRole("menuitem", { name: "Disable" }).click();
    await page
      .getByRole("alertdialog")
      .getByRole("button", { name: "Disable", exact: true })
      .click();
    await expect(member.getByText("Disabled", { exact: true })).toBeVisible();
    await expect(page.getByText("User updated")).toBeVisible();
    watch.expectNoErrors();
  } finally {
    await context.close();
  }
});

test("operators cannot open the Core admin page", async ({ browser }) => {
  const context = await browser.newContext({
    baseURL: WEB_URL,
    storageState: { cookies: [], origins: [] },
  });
  try {
    const page = await context.newPage();
    await loginViaKeycloak(page, "/admin");
    await page.goto("/admin");
    await expect(page).toHaveURL(new RegExp("/unauthorized$"));
  } finally {
    await context.close();
  }
});

test("a platform admin approves an access request in the browser", async ({ browser }) => {
  test.skip(process.env.E2E_CORE_ONBOARDING !== "1", "Requires Core public intake");
  const context = await browser.newContext({
    baseURL: WEB_URL,
    storageState: { cookies: [], origins: [] },
  });
  try {
    const page = await context.newPage();
    const slug = `onboarding-${Date.now().toString(36)}`;
    const response = await page.request.post("/api/v1/access-requests", {
      data: {
        name: "Browser Prospect",
        email: `prospect@${slug}.test`,
        company: slug,
        consent: true,
      },
    });
    expect(response.status()).toBe(202);
    await loginViaKeycloak(page, "/admin", KEYCLOAK_ADMIN);
    await page.goto("/admin");
    await page.getByRole("button", { name: `Approve ${slug}`, exact: true }).click();
    await page.getByRole("button", { name: "Approve request", exact: true }).click();
    const password = page.getByRole("dialog", { name: /Temporary password/ });
    await expect(password).toBeVisible();
    await password.getByRole("button", { name: "Done" }).click();
    await expect(page.getByText(`Approved into client-${slug}`, { exact: true })).toBeVisible();
  } finally {
    await context.close();
  }
});
