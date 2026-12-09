// Shared by the UX specs (*.pw.mjs): sign-in through Keycloak, notes and screenshots under /out.
import fs from "node:fs";

export const HOST = process.env.APP_HOST;
export const AUTH = process.env.AUTH_HOST;
export const RUN = `ux-${Date.now()}`;

/** Notes of one spec file: what the app did at each step, for the ideal-vs-today report. */
export function notebook(file) {
  const notes = [];
  fs.mkdirSync("/out/flows", { recursive: true });
  return (id, step, observed, ok) => {
    notes.push({ id, step, observed, ok });
    fs.writeFileSync(`/out/flows/${file}.json`, JSON.stringify(notes, null, 1));
  };
}

function credentials(name) {
  if (name === "tester") return { email: `tester@${HOST}`, password: process.env.UI_PW };
  return { email: `ux-${name}@${HOST}`, password: fs.readFileSync(`/ux/${name}`, "utf8").trim() };
}

/** Types the password on Keycloak's form: never logged, never in a screenshot (taken after). */
export async function keycloakLogin(page, name) {
  const { email, password } = credentials(name);
  await page.waitForURL((u) => u.host === AUTH);
  await page.locator("#username").fill(email);
  await page.locator("#password").fill(password);
  await page.locator("#kc-login").click();
  await page.waitForURL((u) => u.host === HOST, { timeout: 60_000 });
}

export async function signIn(page, name, next = "/hub") {
  await page.goto(`/login?callbackUrl=${encodeURIComponent(next)}`);
  await page.getByRole("button", { name: /^(Continue|Continuer)/ }).click();
  await keycloakLogin(page, name);
}

export async function toastText(page) {
  const toast = page
    .locator("[role=status], [role=alert], [data-sonner-toast], [data-toast]")
    .last();
  return toast
    .isVisible()
    .then((v) => (v ? toast.innerText() : null))
    .catch(() => null);
}

export async function shot(page, name) {
  await page.screenshot({ path: `/out/flows/${name}.png`, fullPage: true });
}

export const path = (page) => new URL(page.url()).pathname + new URL(page.url()).search;
