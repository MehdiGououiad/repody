import { expect, test } from "@playwright/test";
import { open, openLaunchOptions, watchErrors } from "../helpers/ui";

const PAGES = [
  { path: "/workflows", heading: "Workflows" },
  { path: "/cases", heading: "Pipelines & Approvals" },
  { path: "/settings", heading: "Settings" },
];

test.describe("Navigation and shell", () => {
  test("every Core page loads without an error from the sidebar", async ({ page }) => {
    const watch = watchErrors(page);
    await open(page, "/workflows");
    const nav = page.getByRole("navigation", { name: "Main" });
    for (const { path, heading } of PAGES) {
      await nav.getByRole("link", { name: new RegExp(`^${heading}`) }).click();
      await expect(page).toHaveURL(new RegExp(`${path}$`));
      await expect(page.getByRole("heading", { level: 1, name: heading })).toBeVisible();
      await expect(nav.getByRole("link", { name: new RegExp(`^${heading}`) })).toHaveAttribute(
        "aria-current",
        "page",
      );
    }
    watch.expectNoErrors();
  });

  test("G then a letter navigates between Core pages, C creates a workflow", async ({ page }) => {
    const watch = watchErrors(page);
    await open(page, "/workflows");
    for (const [key, path] of [
      ["p", "/cases"],
      ["s", "/settings"],
      ["w", "/workflows"],
    ]) {
      await page.keyboard.press("g");
      await page.keyboard.press(key);
      await expect(page).toHaveURL(new RegExp(`${path}$`));
    }
    await page.keyboard.press("c");
    await expect(page).toHaveURL(/\/workflows\/new$/);
    watch.expectNoErrors();
  });

  test("a pipeline opens with a title and case details in plain language", async ({ page }) => {
    await page.goto("/cases?new=1");
    const drawer = page.getByRole("dialog", { name: "New pipeline" });
    await openLaunchOptions(drawer);
    await expect(drawer.getByRole("heading", { name: "Case details" })).toBeVisible();
  });

  test("the command palette searches, navigates and switches theme", async ({ page }) => {
    const watch = watchErrors(page);
    await open(page, "/workflows");
    await page.keyboard.press("Control+k");
    const palette = page.getByRole("dialog");
    await expect(palette).toBeVisible();
    await palette.getByRole("combobox").fill("Settings");
    await page.keyboard.press("Enter");
    await expect(page).toHaveURL(/\/settings$/);
    await expect(palette).toBeHidden();

    await page.keyboard.press("/");
    await palette.getByRole("combobox").fill("Dark");
    await page.keyboard.press("Enter");
    await expect(page.locator("html")).toHaveClass(/dark/);
    await page.keyboard.press("Control+k");
    await palette.getByRole("combobox").fill("Light");
    await page.keyboard.press("Enter");
    await expect(page.locator("html")).not.toHaveClass(/dark/);
    watch.expectNoErrors();
  });

  test("unknown pages and workflows show the not-found screen", async ({ page }) => {
    for (const path of ["/does-not-exist", "/workflows/wf-missing/edit"]) {
      const response = await page.goto(path);
      expect(response?.status(), path).toBe(404);
      await expect(page.getByRole("heading", { name: "Nothing here" })).toBeVisible();
    }
  });
});
