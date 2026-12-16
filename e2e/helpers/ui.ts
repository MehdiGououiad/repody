import { type APIRequestContext, expect, type Locator, type Page } from "@playwright/test";
import { API, apiAuthHeaders } from "./api";

/**
 * Collects uncaught page errors, failed React renders logged to console, and 5xx answers.
 */
export function watchErrors(page: Page) {
  const errors: string[] = [];
  page.on("pageerror", (error) => errors.push(`pageerror: ${error.message}`));
  page.on("console", (message) => {
    const text = message.text();
    if (message.type() !== "error") return;
    if (/hmr|webpack-hmr|Failed to load resource|Download the React DevTools/i.test(text)) return;
    errors.push(`console: ${text.slice(0, 300)}`);
  });
  page.on("response", (response) => {
    if (response.status() >= 500) errors.push(`${response.status()} ${response.url()}`);
  });
  return {
    errors,
    expectNoErrors: () => expect(errors, errors.join("\n")).toEqual([]),
  };
}

/** Opens a page and waits until it is interactive (hydrated, initial data loaded). */
export async function open(page: Page, path: string) {
  await page.goto(path);
  await page.waitForLoadState("networkidle");
}

export type TempWorkflow = { id: string; name: string; documentId: string };

const json = { "content-type": "application/json" };

/** Create a throwaway Core workflow with one sample invoice template; remove with `dropWorkflow`. */
export async function createWorkflow(
  request: APIRequestContext,
  name = `QA ${Date.now()}`,
): Promise<TempWorkflow> {
  const documentId = "doc-invoice";
  const created = await request.post(`${API}/v1/workflows`, {
    headers: apiAuthHeaders(json),
    data: {
      name,
      definition: {
        documents: [
          {
            id: documentId,
            documentType: "Invoice",
            schema: [
              {
                id: "f-total",
                name: "total_amount",
                description: "Invoice total amount",
                templateType: "number",
                enumValues: [],
                children: [],
              },
            ],
            extractionInstructions: "",
            markdownExtraction: false,
            extractionIclExamples: [],
          },
        ],
        rules: [],
      },
    },
  });
  expect(created.ok(), await created.text()).toBeTruthy();
  const { id } = (await created.json()) as { id: string };
  return { id, name, documentId };
}

export async function dropWorkflow(request: APIRequestContext, id: string) {
  await request.delete(`${API}/v1/workflows/${encodeURIComponent(id)}`, {
    headers: apiAuthHeaders(),
  });
}

/** Wait for the lazily loaded Core workflow builder to hydrate. */
export async function openBuilder(page: Page, id: string) {
  await page.goto(`/workflows/${encodeURIComponent(id)}/edit`);
  await expect(page.getByRole("textbox", { name: "Workflow name" })).toBeVisible({
    timeout: 60_000,
  });
}

// Chromium sends the real multipart bytes. Only the application misses the successful response.
export async function loseNextResponse(page: Page, pathname: string, count = 1) {
  await page.evaluate(
    ({ target, count }) => {
      let remaining = count;
      const send = window.fetch;
      window.fetch = async (input, init) => {
        const response = await send.call(window, input, init);
        if (new URL(response.url).pathname === target && response.ok) {
          remaining -= 1;
          if (remaining === 0) window.fetch = send;
          await response.arrayBuffer();
          throw new TypeError("Simulated lost submission response");
        }
        return response;
      };
    },
    { target: pathname, count },
  );
}

/** Show the steps and the case details, folded in the launch drawer. */
export async function openLaunchOptions(drawer: Locator) {
  const options = drawer.getByRole("button", { name: "Steps and case details" });
  // A click or a text before the page is interactive is lost: open the options, then fill the form.
  await expect(async () => {
    if ((await options.getAttribute("aria-expanded")) !== "true") await options.click();
    await expect(options).toHaveAttribute("aria-expanded", "true", { timeout: 1_000 });
  }).toPass();
}
