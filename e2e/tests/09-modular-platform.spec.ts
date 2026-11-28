import path from "node:path";
import { expect, type Page, test } from "@playwright/test";

const MODULAR_WEB_URL = process.env.E2E_MODULAR_WEB_URL ?? "http://127.0.0.1:3105";
const FRAUD_ONLY_WEB_URL = process.env.E2E_FRAUD_ONLY_WEB_URL ?? "http://127.0.0.1:3106";

const FIXTURE_DOC = path.join(
  process.cwd(),
  "e2e",
  "fixtures",
  "documents",
  "Facture RETOUCHE remplie AVEC TVA.png",
);

/**
 * Watch for unexpected client/runtime errors while ignoring intentionally offline IDP `/api/v1/*`
 * probes (the zero-GPU modular stack runs Core + Fraud without IDP).
 */
function watchModularErrors(page: Page) {
  const errors: string[] = [];
  page.on("pageerror", (error) => errors.push(`pageerror: ${error.message}`));
  page.on("console", (message) => {
    if (message.type() !== "error") return;
    const text = message.text();
    if (/hmr|webpack-hmr|Failed to load resource|Download the React DevTools/i.test(text)) return;
    errors.push(`console: ${text.slice(0, 300)}`);
  });
  page.on("response", (response) => {
    const url = response.url();
    if (url.includes("/api/v1/")) return;
    if (response.status() >= 500) errors.push(`${response.status()} ${url}`);
  });
  return {
    expectNoErrors: () => expect(errors, errors.join("\n")).toEqual([]),
  };
}

test.describe.serial("Phase 1 Modular Banking Platform E2E", () => {
  let createdFraudAnalysisId = "";

  test("1. Live Hub & Per-Module Service Health", async ({ page }) => {
    const watch = watchModularErrors(page);

    await page.goto(`${MODULAR_WEB_URL}/`);
    await expect(page).toHaveURL(/\/hub$/);
    await expect(
      page.getByRole("heading", { level: 1, name: "Sovereign Automation Hub" }),
    ).toBeVisible();

    // Open Service Health Popover and confirm repody-core and repody-fraud are online with latency.
    const healthTrigger = page.getByRole("button", { name: /^Service health:/ });
    await expect(healthTrigger).toBeVisible();
    await healthTrigger.click();

    const coreRow = page.locator("li", { hasText: "repody-core" });
    await expect(coreRow).toBeVisible();
    await expect(coreRow.getByText(/\d+\s*ms/)).toBeVisible();

    const fraudRow = page.locator("li", { hasText: "repody-fraud" });
    await expect(fraudRow).toBeVisible();
    await expect(fraudRow.getByText(/\d+\s*ms/)).toBeVisible();

    await page.getByRole("button", { name: "Close service health" }).click();

    // Verify live KPI cards populated (no offline dashes) for Fraud Shield & Pipelines.
    await expect(page.getByText("Immutable SHA-256 ledger")).toBeVisible();
    await expect(page.getByText("Review flagged scans")).toBeVisible();

    watch.expectNoErrors();
  });

  test("2. Real Fraud Shield Scan -> Forensic Workbench -> Live Scan Queue", async ({ page }) => {
    const watch = watchModularErrors(page);

    await page.goto(`${MODULAR_WEB_URL}/fraud`);
    await expect(page.getByRole("heading", { level: 1, name: "Fraud Shield" })).toBeVisible();

    await page
      .getByRole("button", { name: /New forensic scan/ })
      .first()
      .click();
    const drawer = page.getByRole("dialog");
    await expect(drawer.getByRole("heading", { name: "New forensic scan" })).toBeVisible();

    // Upload a real document from e2e/fixtures/documents/.
    await drawer.locator('input[type="file"]').setInputFiles(FIXTURE_DOC);
    await expect(drawer.getByText("Facture RETOUCHE remplie AVEC TVA.png")).toBeVisible();

    // Expand Cross-check extracted JSON and submit deterministic Tier-2 mismatches.
    await drawer.getByRole("button", { name: /Cross-check extracted JSON/ }).click();
    await drawer
      .getByLabel(/Optional extracted JSON/)
      .fill('{"iban":"INVALID_IBAN","subtotal":"100.00","tax":"20.00","total":"999.00"}');

    await drawer.getByRole("button", { name: /Run forensic scan/ }).click();

    // Verify navigation to /fraud/[id].
    await expect(page).toHaveURL(/\/fraud\/frd-[a-zA-Z0-9_-]+$/);
    const match = page.url().match(/\/fraud\/(frd-[^/?#]+)/);
    expect(match).not.toBeNull();
    createdFraudAnalysisId = match?.[1] ?? "";

    // Verify real risk score Meter > 0.
    const meter = page.getByRole("meter", { name: "Forensic Risk Score" });
    await expect(meter).toBeVisible();
    const score = Number(await meter.getAttribute("aria-valuenow"));
    expect(score).toBeGreaterThan(0);

    // Verify tiered Accordion findings (Tier 2 math + invalid IBAN).
    await expect(page.getByText("Tier 2 · Cross-Field Math & Identity")).toBeVisible();
    await expect(page.getByText("INVALID_IBAN", { exact: true }).first()).toBeVisible();
    await expect(page.getByText("MATH_TOTAL_MISMATCH", { exact: true }).first()).toBeVisible();

    // Verify ForensicViewer toolbar & controls (when visual evidence is produced) or viewer surface.
    const toolbar = page.getByRole("toolbar", { name: "Forensic viewer controls" });
    await expect(toolbar).toBeVisible();
    await expect(toolbar.getByRole("button", { name: "Zoom in" })).toBeVisible();
    await expect(toolbar.getByRole("button", { name: "Zoom out" })).toBeVisible();
    await expect(toolbar.getByRole("button", { name: "Reset zoom" })).toBeVisible();
    await toolbar.getByRole("button", { name: "Zoom in" }).click();
    await toolbar.getByRole("button", { name: "Reset zoom" }).click();

    // Verify the scan appears in /fraud's live queue.
    await page.goto(`${MODULAR_WEB_URL}/fraud`);
    await expect(page.getByText("Facture RETOUCHE remplie AVEC TVA.png")).toBeVisible();
    await expect(page.getByText("1 scan")).toBeVisible();

    watch.expectNoErrors();
  });

  test("3. Pipelines & Approvals + Four-Eyes Segregation of Duties + SHA-256 Audit Chain + Live Hub KPIs", async ({
    page,
  }) => {
    const watch = watchModularErrors(page);
    expect(createdFraudAnalysisId).toMatch(/^frd-/);

    // Start from the Fraud Shield analysis and click Escalate to Pipelines & Approvals.
    await page.goto(`${MODULAR_WEB_URL}/fraud/${createdFraudAnalysisId}`);
    await page.getByRole("link", { name: /Escalate to Pipelines & Approvals/ }).click();
    await expect(page).toHaveURL(/\/cases\?new=1&fraudAnalysisId=frd-/);

    const drawer = page.getByRole("dialog");
    await expect(drawer.getByRole("heading", { name: "New governance pipeline" })).toBeVisible();

    await drawer.getByLabel("External reference").fill("E2E-BANK-001");

    // Add initial structured field invoice.total = 1000.00 alongside the prefilled fraudAnalysisId.
    await drawer.getByRole("button", { name: "Add field" }).click();
    await drawer.getByLabel("Field path").last().fill("invoice.total");
    await drawer.getByLabel("Field value").last().fill("1000.00");

    await drawer.getByRole("button", { name: /Launch pipeline/ }).click();

    // Verify navigation to /cases/[id]?approvalId=...
    await expect(page).toHaveURL(/\/cases\/case-[a-zA-Z0-9_-]+\?approvalId=apr-[a-zA-Z0-9_-]+/);
    const approvalId = new URL(page.url()).searchParams.get("approvalId") ?? "";
    expect(approvalId).toMatch(/^apr-/);
    await expect(page.getByRole("heading", { level: 1, name: "E2E-BANK-001" })).toBeVisible();

    // Switch dev actor to Maker (maker-alice).
    await page.getByRole("button", { name: /Dev mode: simulate actor identity/ }).click();
    const devActorInput = page.getByLabel("Dev actor subject override");
    await devActorInput.fill("maker-alice");

    // Click Override on the invoice.total structured payload row.
    const totalRow = page.locator("tr", { hasText: "invoice.total" });
    await expect(totalRow).toBeVisible();
    await totalRow.getByRole("button", { name: "Override" }).click();

    // Stage override to 1050.00 with mandatory reason and submit to Checker.
    await page.getByLabel("New value").fill("1050.00");
    await page.getByLabel("Mandatory override reason").fill("Verified against signed contract");
    await page.getByRole("button", { name: "Stage override" }).click();
    await expect(page.getByText("Staged overrides (1)")).toBeVisible();

    await page.getByRole("button", { name: "Submit to Checker" }).click();

    // Verify Segregation of Duties: self-approval block banner & disabled Approve button for maker-alice.
    await expect(page.getByText(/Segregation of duties enforced/i).first()).toBeVisible();
    const approveBtn = page.getByRole("button", { name: "Approve", exact: true });
    await expect(approveBtn).toBeDisabled();

    // Direct API check: POST /api/core/v1/approvals/{id}/check as maker-alice returns HTTP 403.
    const selfCheckRes = await page.request.post(
      `${MODULAR_WEB_URL}/api/core/v1/approvals/${approvalId}/check`,
      {
        headers: {
          "Content-Type": "application/json",
          "X-Dev-User": "maker-alice",
        },
        data: { decision: "approved", note: "Self-approval must fail" },
      },
    );
    expect(selfCheckRes.status()).toBe(403);

    // Switch dev actor to Checker (checker-bob) and approve via confirmAction AlertDialog.
    await devActorInput.fill("checker-bob");
    await expect(page.getByText(/Segregation of duties enforced/i)).toHaveCount(0);
    await expect(approveBtn).toBeEnabled();

    await page.getByLabel("Checker decision note").fill("Verified signed contract and amount.");
    await approveBtn.click();

    const confirmDialog = page.getByRole("alertdialog");
    await expect(confirmDialog).toBeVisible();
    await confirmDialog.getByRole("button", { name: "Approve", exact: true }).click();
    await expect(confirmDialog).toBeHidden();

    // Verify immutable decision receipt shows approved with distinct Maker and Checker.
    await expect(page.getByText("Immutable decision receipt")).toBeVisible();
    await expect(page.getByText("maker-alice", { exact: true }).first()).toBeVisible();
    await expect(page.getByText("checker-bob", { exact: true }).first()).toBeVisible();

    // Switch to Audit trail Timeline tab and confirm chronological events appear.
    const auditTab = page.getByRole("tab", { name: "Audit trail" });
    await auditTab.click();
    await expect(auditTab).toHaveAttribute("aria-selected", "true");
    await expect(page.getByText("case.created")).toBeVisible();
    await expect(page.getByText("approval.created")).toBeVisible();
    await expect(page.getByText("approval.maker_submitted")).toBeVisible();
    await expect(page.getByText("approval.checker_decided")).toBeVisible();

    // Verify SHA-256 audit chain integrity via API.
    const verifyRes = await page.request.get(`${MODULAR_WEB_URL}/api/core/v1/audit-events/verify`);
    expect(verifyRes.status()).toBe(200);
    const verifyBody = (await verifyRes.json()) as {
      valid: boolean;
      checked_count: number;
      first_broken_id: string | null;
    };
    expect(verifyBody.valid).toBe(true);
    expect(verifyBody.checked_count).toBeGreaterThanOrEqual(4);
    expect(verifyBody.first_broken_id).toBeNull();

    // Revisit /hub and verify live KPI counters updated after the Fraud scan & Approval pipeline.
    await page.goto(`${MODULAR_WEB_URL}/hub`);
    await expect(page.getByText("1 high or critical")).toBeVisible();
    await page.getByRole("button", { name: "Verify audit chain" }).click();
    await expect(page.getByText(/SHA-256 audit chain verified intact/).first()).toBeVisible();

    watch.expectNoErrors();
  });

  test("4. Single-Module Fraud-Only Isolation (port 3106)", async ({ page }) => {
    const watch = watchModularErrors(page);

    await page.goto(`${FRAUD_ONLY_WEB_URL}/`);
    await expect(page).toHaveURL(`${FRAUD_ONLY_WEB_URL}/fraud`);
    await expect(page.getByRole("heading", { level: 1, name: "Fraud Shield" })).toBeVisible();

    // Confirm ZERO WorkspaceSwitcher and ZERO Hub/Pipelines/IDP navigation links.
    await expect(page.getByRole("button", { name: "Workspace" })).toHaveCount(0);
    const nav = page.getByRole("navigation", { name: "Main" });
    await expect(nav.getByRole("link", { name: "Fraud Shield" })).toBeVisible();
    await expect(nav.getByRole("link", { name: /Platform Hub/i })).toHaveCount(0);
    await expect(nav.getByRole("link", { name: /Pipelines/i })).toHaveCount(0);
    await expect(
      nav.getByRole("link", { name: /Overview|Workflows|Runs|Control room/i }),
    ).toHaveCount(0);

    // Verify /api/idp/v1/healthz/live returns 404 in Fraud-only isolation.
    const idpHealth = await page.request.get(`${FRAUD_ONLY_WEB_URL}/api/idp/v1/healthz/live`);
    expect(idpHealth.status()).toBe(404);

    watch.expectNoErrors();
  });
});
