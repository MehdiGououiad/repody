import { expect, test } from "@playwright/test";
import { API, apiAuthHeaders } from "../helpers/api";
import { fetchOidcEnabled } from "../helpers/auth";
import { WEB_URL } from "../helpers/env";

test.describe("Authentication", () => {
  test("unauthenticated API calls are rejected when OIDC is enabled", async ({ browser }) => {
    test.skip(!(await fetchOidcEnabled()), "OIDC disabled on this stack");

    const context = await browser.newContext({
      baseURL: WEB_URL,
      storageState: { cookies: [], origins: [] },
    });
    const page = await context.newPage();
    try {
      await page.goto("/login");
      const status = await page.evaluate(async () => {
        const response = await fetch("/api/core/v1/workflows");
        return response.status;
      });
      expect(status).toBe(401);
    } finally {
      await context.close();
    }
  });

  test("unauthenticated users are redirected to login preserving query string", async ({
    browser,
  }) => {
    test.skip(!(await fetchOidcEnabled()), "OIDC disabled on this stack");

    const context = await browser.newContext({
      baseURL: WEB_URL,
      storageState: { cookies: [], origins: [] },
    });
    const page = await context.newPage();
    try {
      await page.goto("/cases?new=1");
      await expect(page).toHaveURL(/\/login\?callbackUrl=%2Fcases%3Fnew%3D1/);
      await expect(page.getByRole("button", { name: /^Continue$/ })).toBeVisible();
    } finally {
      await context.close();
    }
  });

  test("authenticated session reaches workflows", async ({ page }) => {
    test.skip(!(await fetchOidcEnabled()), "OIDC disabled on this stack");

    await page.goto("/workflows");
    await expect(page).toHaveURL(/\/workflows/);
    await expect(page.getByRole("heading", { level: 1, name: "Workflows" })).toBeVisible();
  });

  test("Core API accepts authenticated workflow list when OIDC is enabled", async ({ request }) => {
    test.skip(!(await fetchOidcEnabled()), "OIDC disabled on this stack");

    const res = await request.get(`${API}/v1/workflows`, {
      headers: apiAuthHeaders(),
    });
    expect(res.ok()).toBeTruthy();
    const body = (await res.json()) as unknown[];
    expect(Array.isArray(body)).toBeTruthy();
  });
});
