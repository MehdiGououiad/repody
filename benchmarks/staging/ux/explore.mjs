// Discovery pass of the UI test plan (docs/testing/ux.md): every page, per persona and language.
// Records the accessibility tree, axe violations, timings, English left on French pages, console errors
// and a screenshot. Runs in the Playwright container on the VPS (benchmarks/staging/ux.sh explore).
import fs from "node:fs";
import AxeBuilder from "@axe-core/playwright";
import { chromium } from "@playwright/test";

const APP = `https://${process.env.APP_HOST}`;
const AUTH = process.env.AUTH_HOST;
const ALLOWED_ACCESS_HOSTS = new Set([process.env.APP_HOST, AUTH].filter(Boolean));
const OUT = "/out/explore";
const englishOnly = new Set(JSON.parse(fs.readFileSync("en-only-strings.json", "utf8")));
const personas = (process.env.PERSONAS || "tester,checker,admin,viewer").split(",");
const langs = (process.env.LANGS || "en,fr").split(",");
const viewports = (process.env.VIEWPORTS || "1440x900")
  .split(",")
  .map((entry) => entry.trim().split("x").map(Number))
  .filter(([w, h]) => Number.isFinite(w) && Number.isFinite(h) && w > 0 && h > 0);
fs.mkdirSync(OUT, { recursive: true });

function password(name) {
  return name === "tester" ? process.env.UI_PW : fs.readFileSync(`/ux/${name}`, "utf8").trim();
}
function email(name) {
  return name === "tester"
    ? `tester@${process.env.APP_HOST}`
    : `ux-${name}@${process.env.APP_HOST}`;
}

function accessHeaders() {
  if (!process.env.CF_ID || !process.env.CF_SECRET) return undefined;
  return {
    "CF-Access-Client-Id": process.env.CF_ID,
    "CF-Access-Client-Secret": process.env.CF_SECRET,
  };
}

async function signIn(page, name) {
  await page.goto(`${APP}/login?callbackUrl=%2Fhub`);
  await page.getByRole("button", { name: /^(Continue|Continuer)/ }).click();
  await page.waitForURL((u) => u.host === AUTH, { timeout: 30000 });
  await page.locator("#username").fill(email(name));
  await page.locator("#password").fill(password(name));
  await page.locator("#kc-login").click();
  await page.waitForURL((u) => u.host === process.env.APP_HOST, { timeout: 60000 });
}

function firstId(value, prefix) {
  if (Array.isArray(value)) {
    for (const item of value) {
      const id = firstId(item, prefix);
      if (id) return id;
    }
  } else if (value && typeof value === "object") {
    if (typeof value.id === "string" && (!prefix || value.id.startsWith(prefix))) return value.id;
    for (const v of Object.values(value)) {
      const id = firstId(v, prefix);
      if (id) return id;
    }
  }
  return null;
}

async function apiJson(page, path) {
  const r = await page.request.get(`${APP}/api/core/v1${path}`, { headers: accessHeaders() });
  const contentType = r.headers()["content-type"] || "";
  if (!r.ok() || !contentType.includes("application/json")) {
    return { error: `HTTP ${r.status()} (${contentType || "no content-type"})` };
  }
  return r.json();
}

async function measure(page) {
  return page.evaluate(
    () =>
      new Promise((resolve) => {
        const nav = performance.getEntriesByType("navigation")[0];
        let lcp = null;
        new PerformanceObserver((list) => {
          const entries = list.getEntries();
          lcp = entries[entries.length - 1]?.startTime ?? lcp;
        }).observe({ type: "largest-contentful-paint", buffered: true });
        setTimeout(
          () =>
            resolve({
              ttfb: nav ? Math.round(nav.responseStart) : null,
              domLoaded: nav ? Math.round(nav.domContentLoadedEventEnd) : null,
              lcp: lcp && Math.round(lcp),
            }),
          300,
        );
      }),
  );
}

async function visibleEnglish(page) {
  const texts = await page.evaluate(() => {
    const seen = [];
    const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
    while (walker.nextNode()) {
      const el = walker.currentNode.parentElement;
      const t = walker.currentNode.textContent.trim();
      if (t && el && el.offsetParent !== null) seen.push(t);
    }
    for (const el of document.querySelectorAll("[aria-label],[placeholder],[title]")) {
      for (const a of ["aria-label", "placeholder", "title"]) {
        const v = el.getAttribute(a);
        if (v) seen.push(v.trim());
      }
    }
    return seen;
  });
  return [...new Set(texts.filter((t) => englishOnly.has(t)))];
}

async function createScopedContext(browser, lang, width, height) {
  const context = await browser.newContext({
    locale: lang === "fr" ? "fr-FR" : "en-US",
    viewport: { width, height },
  });
  const headers = accessHeaders();
  if (headers) {
    await context.route("**/*", (route) => {
      const host = new URL(route.request().url()).host;
      if (!ALLOWED_ACCESS_HOSTS.has(host)) return route.continue();
      return route.continue({ headers: { ...route.request().headers(), ...headers } });
    });
  }
  await context.addCookies([{ name: "wb_locale", value: lang, url: APP }]);
  return context;
}

async function discoverPages(page) {
  const casesData = await apiJson(page, "/cases?limit=1");
  const fraudData = await apiJson(page, "/fraud/analyses?limit=1");
  const workflowsData = await apiJson(page, "/workflows");
  const caseId = casesData?.error ? null : firstId(casesData, "case");
  const fraudId = fraudData?.error ? null : firstId(fraudData);
  const workflowId = workflowsData?.error ? null : firstId(workflowsData);
  return [
    "/hub",
    "/cases",
    "/cases?new=1",
    caseId && `/cases/${caseId}`,
    "/fraud",
    fraudId && `/fraud/${fraudId}`,
    "/workflows",
    "/workflows/new",
    workflowId && `/workflows/${workflowId}/edit`,
    "/settings",
    "/admin",
    "/does-not-exist",
  ].filter(Boolean);
}

async function auditPage(page, consoleErrors, { name, lang, viewportLabel, path }) {
  const slug = `${name}-${lang}-${viewportLabel}-${path.replace(/[^a-z0-9]+/gi, "_").slice(0, 50)}`;
  const started = Date.now();
  consoleErrors.length = 0;
  const response = await page
    .goto(`${APP}${path}`, { waitUntil: "networkidle", timeout: 60000 })
    .catch((e) => e);
  const finalPath = new URL(page.url()).pathname;
  const h1 = await page
    .locator("h1")
    .allTextContents()
    .catch(() => []);
  const row = {
    persona: name,
    lang,
    viewport: viewportLabel,
    path,
    finalPath,
    status: response?.status?.() ?? String(response).split("\n")[0],
    accessDenied:
      finalPath.startsWith("/unauthorized") ||
      h1.some((text) => /access denied|accès refusé|unauthorized/i.test(text)),
    ms: Date.now() - started,
    title: await page.title(),
    h1,
  };
  row.timing = await measure(page).catch(() => null);
  row.axe = await new AxeBuilder({ page })
    .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"])
    .analyze()
    .then((r) =>
      r.violations.map((v) => ({
        id: v.id,
        impact: v.impact,
        nodes: v.nodes.length,
        help: v.help,
        target: v.nodes[0]?.target,
      })),
    )
    .catch((e) => String(e).split("\n")[0]);
  if (lang === "fr") row.english = await visibleEnglish(page);
  row.consoleErrors = [...consoleErrors];
  const aria = await page
    .locator("main")
    .ariaSnapshot()
    .catch(() => page.locator("body").ariaSnapshot());
  fs.writeFileSync(`${OUT}/${slug}.aria.yml`, aria);
  await page.screenshot({ path: `${OUT}/${slug}.png`, fullPage: true });
  process.stdout.write(
    `${name} ${lang} ${viewportLabel} ${path} -> ${row.finalPath} ${row.ms}ms axe=${Array.isArray(row.axe) ? row.axe.length : row.axe}\n`,
  );
  return row;
}

async function runSession(browser, report, name, lang, [width, height]) {
  const viewportLabel = `${width}x${height}`;
  const context = await createScopedContext(browser, lang, width, height);
  const page = await context.newPage();
  const consoleErrors = [];
  page.on("console", (m) => m.type() === "error" && consoleErrors.push(m.text().slice(0, 200)));
  page.on("pageerror", (e) => consoleErrors.push(`pageerror: ${String(e).slice(0, 200)}`));
  try {
    await signIn(page, name);
  } catch (e) {
    report.push({ persona: name, lang, viewport: viewportLabel, signIn: String(e).split("\n")[0] });
    await page.screenshot({ path: `${OUT}/${name}-${lang}-${viewportLabel}-signin.png` });
    await context.close();
    return;
  }
  for (const path of await discoverPages(page)) {
    report.push(await auditPage(page, consoleErrors, { name, lang, viewportLabel, path }));
  }
  await context.close();
}

const report = [];
const browser = await chromium.launch();
for (const name of personas) {
  for (const lang of langs) {
    for (const vp of viewports) {
      await runSession(browser, report, name, lang, vp);
    }
  }
}
await browser.close();
fs.writeFileSync(`${OUT}/report.json`, JSON.stringify(report, null, 1));
