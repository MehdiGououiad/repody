// Discovery pass of the UI test plan (docs/TEST-PLAN-UX.md): every page, per persona and language.
// Records the accessibility tree, axe violations, timings, English left on French pages, console errors
// and a screenshot. Runs in the Playwright container on the VPS (benchmarks/staging/ux.sh explore).
import fs from "node:fs";
import AxeBuilder from "@axe-core/playwright";
import { chromium } from "@playwright/test";

const APP = `https://${process.env.APP_HOST}`;
const AUTH = process.env.AUTH_HOST;
const OUT = "/out/explore";
const englishOnly = new Set(JSON.parse(fs.readFileSync("en-only-strings.json", "utf8")));
const personas = (process.env.PERSONAS || "tester,checker,admin,viewer").split(",");
const langs = (process.env.LANGS || "en,fr").split(",");
fs.mkdirSync(OUT, { recursive: true });

function password(name) {
  return name === "tester" ? process.env.UI_PW : fs.readFileSync(`/ux/${name}`, "utf8").trim();
}
function email(name) {
  return name === "tester"
    ? `tester@${process.env.APP_HOST}`
    : `ux-${name}@${process.env.APP_HOST}`;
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
  const r = await page.request.get(`${APP}/api/core/v1${path}`);
  return r.ok() ? r.json() : null;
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

const report = [];
const browser = await chromium.launch();
for (const name of personas) {
  for (const lang of langs) {
    const context = await browser.newContext({
      extraHTTPHeaders: {
        "CF-Access-Client-Id": process.env.CF_ID,
        "CF-Access-Client-Secret": process.env.CF_SECRET,
      },
      locale: lang === "fr" ? "fr-FR" : "en-US",
      viewport: { width: 1440, height: 900 },
    });
    await context.addCookies([{ name: "wb_locale", value: lang, url: APP }]);
    const page = await context.newPage();
    const consoleErrors = [];
    page.on("console", (m) => m.type() === "error" && consoleErrors.push(m.text().slice(0, 200)));
    page.on("pageerror", (e) => consoleErrors.push(`pageerror: ${String(e).slice(0, 200)}`));
    try {
      await signIn(page, name);
    } catch (e) {
      report.push({ persona: name, lang, signIn: String(e).split("\n")[0] });
      await page.screenshot({ path: `${OUT}/${name}-${lang}-signin.png` });
      await context.close();
      continue;
    }
    const caseId = firstId(await apiJson(page, "/cases?limit=1"), "case");
    const fraudId = firstId(await apiJson(page, "/fraud/analyses?limit=1"));
    const workflowId = firstId(await apiJson(page, "/workflows"));
    const pages = [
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
    for (const path of pages) {
      const slug = `${name}-${lang}-${path.replace(/[^a-z0-9]+/gi, "_").slice(0, 50)}`;
      const started = Date.now();
      consoleErrors.length = 0;
      const response = await page
        .goto(`${APP}${path}`, { waitUntil: "networkidle", timeout: 60000 })
        .catch((e) => e);
      const row = {
        persona: name,
        lang,
        path,
        finalPath: new URL(page.url()).pathname,
        status: response?.status?.() ?? String(response).split("\n")[0],
        ms: Date.now() - started,
        title: await page.title(),
        h1: await page
          .locator("h1")
          .allTextContents()
          .catch(() => []),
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
      row.aria = await page
        .locator("main")
        .ariaSnapshot()
        .catch(() => page.locator("body").ariaSnapshot());
      fs.writeFileSync(`${OUT}/${slug}.aria.yml`, row.aria);
      delete row.aria;
      await page.screenshot({ path: `${OUT}/${slug}.png`, fullPage: true });
      report.push(row);
      process.stdout.write(
        `${name} ${lang} ${path} -> ${row.finalPath} ${row.ms}ms axe=${Array.isArray(row.axe) ? row.axe.length : row.axe}\n`,
      );
    }
    await context.close();
  }
}
await browser.close();
fs.writeFileSync(`${OUT}/report.json`, JSON.stringify(report, null, 1));
