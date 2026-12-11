import { expect, test } from "@playwright/test";
import { fetchOidcEnabled, loginViaKeycloak } from "../helpers/auth";
import { KEYCLOAK_VIEWER, WEB_URL } from "../helpers/env";
import { watchErrors } from "../helpers/ui";

test("a viewer reads Core pages without write or admin controls", async ({ browser }) => {
  test.skip(!(await fetchOidcEnabled()), "OIDC disabled on this stack");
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

    await nav.getByRole("link", { name: /^Settings/ }).click();
    await expect(page.getByRole("heading", { name: "Your account" })).toBeVisible();
    await expect(
      page.getByRole("definition").filter({ hasText: KEYCLOAK_VIEWER.name }),
    ).toBeVisible();
    await expect(page).not.toHaveURL(/unauthorized/);
    watch.expectNoErrors();
  } finally {
    await context.close();
  }
});
