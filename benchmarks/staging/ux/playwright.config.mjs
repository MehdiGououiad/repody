// The UI test plan's flow specs (docs/TEST-PLAN-UX.md), run on the server by benchmarks/staging/ux.sh.
import { defineConfig } from "@playwright/test";

export default defineConfig({
  testDir: ".",
  // Not *.spec.mjs: `bun test` in CI would pick that up.
  testMatch: /.*\.pw\.mjs/,
  workers: 1,
  timeout: 300_000,
  expect: { timeout: 20_000 },
  reporter: [["list"], ["json", { outputFile: "/out/flows/results.json" }]],
  outputDir: "/out/flows/artifacts",
  use: {
    baseURL: `https://${process.env.APP_HOST}`,
    extraHTTPHeaders: {
      "CF-Access-Client-Id": process.env.CF_ID ?? "",
      "CF-Access-Client-Secret": process.env.CF_SECRET ?? "",
    },
    locale: "en-US",
    viewport: { width: 1440, height: 900 },
    screenshot: "on",
    trace: "retain-on-failure",
  },
});
