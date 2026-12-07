import { getRecords, getStatus, paise, resetData, seedSettlements, STATEMENT_CSV, UTR } from "./support/seed";
import { expect, ledgerRow, statusTab, test } from "./support/test";

test.beforeEach(async ({ request }) => {
  await resetData(request);
  await seedSettlements(request);
});

test("uploading a messy bank CSV fills the KPI cards and conserves the trial balance", async ({ page, request }) => {
  await page.goto("/");
  await expect(page.getByText("No bank statement loaded for this reconciliation cycle")).toBeVisible();

  await page.getByRole("button", { name: "Upload Statement", exact: true }).click();
  await page.locator('input[type="file"]').setInputFiles(STATEMENT_CSV);
  await expect(page.getByText("Standard bank statement format recognized")).toBeVisible();
  const [upload] = await Promise.all([
    page.waitForResponse((r) => r.url().includes("/api/v1/bank/upload")),
    page.getByRole("button", { name: "Upload & Reconcile" }).click(),
  ]);
  expect(upload.ok()).toBeTruthy();
  const result = (await upload.json()).data;
  expect(result).toMatchObject({ inserted_count: 7, duplicate_count: 0 });
  expect(result.validation_errors).toHaveLength(1);
  await expect(page.getByRole("heading", { name: /Upload Bank Statement/ })).toBeHidden();

  // KPI cards
  const ingested = page.getByRole("button", { name: "Filter by All Ingested Records" });
  await expect(ingested).toContainText("7 txns");
  await expect(ingested).toContainText("₹ 2,33,317.00");
  await expect(ingested).toContainText("+₹ 2,33,258.00 Cr");
  await expect(ingested).toContainText("-₹ 59.00 Dr");
  await expect(ingested).toContainText("Net: ₹ 2,33,199.00");

  const reconciled = page.getByRole("button", { name: "Filter by Matched Records" });
  await expect(reconciled).toContainText("2 txns");
  await expect(reconciled).toContainText("28.6%");
  await expect(reconciled).toContainText("(₹ 1,46,460.00)");

  const review = page.getByRole("button", { name: "Filter by Review Required" });
  await expect(review).toContainText("(1 suggested, 2 conflict)");

  const variance = page.getByRole("button", { name: "Filter by Exceptions & Unresolved Variance" });
  await expect(variance).toContainText("2 txns");
  await expect(variance).toContainText("₹ 86,857.00");

  // Trial balance strip. It prints the review bucket as a row count, so the amounts that can be
  // added up on screen are: ingested = reconciled + pending variance.
  const control = page.getByText("Reconciliation Control:").locator("..");
  await expect(control).toContainText(
    "Ingested (₹ 2,33,317.00) = Reconciled (₹ 1,46,460.00) + Review Pending (3 txns) + Exceptions (₹ 18,509.00)",
  );
  await expect(page.getByText("Variance Pending CA Audit: ₹ 86,857.00")).toBeVisible();
  const shown = await control.innerText();
  const shownIngested = shown.match(/Ingested \(([^)]+)\)/)![1];
  const shownReconciled = shown.match(/Reconciled \(([^)]+)\)/)![1];
  const shownVariance = (await page.getByText(/^Variance Pending CA Audit:/).innerText()).split(":")[1];
  expect(paise(shownReconciled) + paise(shownVariance)).toBe(paise(shownIngested));

  // Conservation behind the cards: every ingested rupee sits in exactly one bucket, and no row is lost.
  const status = await getStatus(request);
  const buckets = [
    status.total_reconciled_amount,
    status.total_suggested_amount!,
    status.total_conflict_amount!,
    status.total_pending_amount!,
    status.total_exception_amount,
  ];
  expect(buckets.reduce((sum, amount) => sum + paise(amount), 0)).toBe(paise(status.total_ingested_amount));
  const records = await getRecords(request);
  expect(records.reduce((sum, record) => sum + paise(record.bank_amount), 0)).toBe(paise("233317.00"));

  // Ledger
  await expect(statusTab(page, "All Records", 7)).toBeVisible();
  await expect(statusTab(page, "Matched", 2)).toBeVisible();
  await expect(statusTab(page, "Suggested", 1)).toBeVisible();
  await expect(statusTab(page, "Conflicts", 2)).toBeVisible();
  await expect(statusTab(page, "Exceptions", 2)).toBeVisible();
  await expect(ledgerRow(page, UTR.exactNeft)).toContainText("EXACT MATCH");
  await expect(ledgerRow(page, UTR.exactCms)).toContainText("setl_e2eExact0002");
  await expect(ledgerRow(page, UTR.suggested)).toContainText("98% SUGGESTED");
  await expect(ledgerRow(page, UTR.shared)).toHaveCount(2);
  await expect(ledgerRow(page, UTR.unknown)).toContainText("EXCEPTION");
});
