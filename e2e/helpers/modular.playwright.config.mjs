import path from "node:path";
import { defineConfig, devices } from "@playwright/test";

const modularWebUrl = process.env.E2E_MODULAR_WEB_URL ?? "http://127.0.0.1:3105";
const outputDir =
  process.env.E2E_MODULAR_OUTPUT_DIR ?? path.join(process.cwd(), "test-results", "modular");

export default defineConfig({
  testDir: path.join(process.cwd(), "e2e", "tests"),
  outputDir,
  fullyParallel: false,
  forbidOnly: !!process.env.CI,
  retries: process.env.CI ? 1 : 0,
  workers: 1,
  reporter: [
    ["list"],
    ["html", { open: "never", outputFolder: path.join(process.cwd(), "e2e", "report", "modular") }],
  ],
  timeout: 120_000,
  expect: { timeout: 20_000 },
  use: {
    baseURL: modularWebUrl,
    trace: "on-first-retry",
    screenshot: "only-on-failure",
    locale: "en-US",
    extraHTTPHeaders: { "Accept-Language": "en-US" },
  },
  projects: [
    {
      name: "chromium",
      use: { ...devices["Desktop Chrome"] },
    },
  ],
});
