import fs from "node:fs";
import path from "node:path";
import { type APIRequestContext, expect, test as setup } from "@playwright/test";
import {
  fetchKeycloakToken,
  fetchOidcEnabled,
  loginViaKeycloak,
  writeAuthArtifacts,
} from "./helpers/auth";
import { API_URL, KEYCLOAK_MANAGER, MANAGER_STORAGE_PATH, WEB_URL } from "./helpers/env";

/**
 * Playwright setup project: waits for Core API + web shell, signs in once through Keycloak
 * and persists storage state for all browser specs.
 */
setup.setTimeout(240_000);

async function answers(request: APIRequestContext, url: string): Promise<boolean> {
  return request.get(url).then(
    (response) => response.ok(),
    () => false,
  );
}

setup("stack is up", async ({ request }) => {
  await expect
    .poll(() => answers(request, `${API_URL}/v1/healthz`), { timeout: 180_000 })
    .toBe(true);
  await expect.poll(() => answers(request, `${WEB_URL}/login`), { timeout: 180_000 }).toBe(true);
});

setup("sign in", async ({ page }) => {
  if (await fetchOidcEnabled()) {
    const token = await fetchKeycloakToken();
    await loginViaKeycloak(page, "/workflows");
    writeAuthArtifacts(token, JSON.stringify(await page.context().storageState(), null, 2));
  } else {
    writeAuthArtifacts("", JSON.stringify({ cookies: [], origins: [] }));
  }
});

setup("sign in as the company's administrator", async ({ page }) => {
  if (await fetchOidcEnabled()) await loginViaKeycloak(page, "/workflows", KEYCLOAK_MANAGER);
  fs.mkdirSync(path.dirname(MANAGER_STORAGE_PATH), { recursive: true });
  await page.context().storageState({ path: MANAGER_STORAGE_PATH });
});
