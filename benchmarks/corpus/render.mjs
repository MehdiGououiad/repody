// Print the generated HTML documents to digital PDFs with Chromium (docs/testing/end-to-end.md, section 1b).
//   bun benchmarks/corpus/render.mjs benchmarks/corpus/.data/generated
// Reads <dir>/html/*.html, writes <dir>/pdf/<id>.pdf. Scans and OCR layers are made from these PDFs by degrade.sh.
import { mkdir, readdir } from "node:fs/promises";
import { join, resolve } from "node:path";
import { pathToFileURL } from "node:url";
import { chromium } from "@playwright/test";

const dir = resolve(process.argv[2] ?? "benchmarks/corpus/.data/generated");
await mkdir(join(dir, "pdf"), { recursive: true });
const browser = await chromium.launch();
const page = await browser.newPage();
const files = (await readdir(join(dir, "html"))).filter((name) => name.endsWith(".html")).sort();
for (const name of files) {
  await page.goto(pathToFileURL(join(dir, "html", name)).href, { waitUntil: "load" });
  await page.pdf({
    path: join(dir, "pdf", name.replace(/\.html$/, ".pdf")),
    format: "A4",
    preferCSSPageSize: true,
    printBackground: true,
    displayHeaderFooter: true,
    headerTemplate: "<span></span>",
    footerTemplate:
      '<div style="font-size:7pt;width:100%;text-align:center;color:#666">Page <span class="pageNumber"></span> / <span class="totalPages"></span></div>',
  });
}
await browser.close();
process.stdout.write(`${files.length} PDFs: ${join(dir, "pdf")}\n`);
