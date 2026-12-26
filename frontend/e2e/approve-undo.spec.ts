import { getRecord, getStatus, resetData, seedSettlements, uploadStatement, UTR } from "./support/seed";
import { clickAndWaitForApi, expect, ledgerRow, openDashboard, statusTab, test } from "./support/test";

test.beforeEach(async ({ request }) => {
  await resetData(request);
  await seedSettlements(request);
  await uploadStatement(request);
});

test("an approved suggestion is still approved after a reload", async ({ page, request }) => {
  await openDashboard(page);
  const row = ledgerRow(page, UTR.suggested);
  await expect(row).toContainText("98% SUGGESTED");

  await clickAndWaitForApi(page, row.getByTitle("Approve Settlement Match"), /\/approve$/);
  await expect(row).toContainText("CA APPROVED");

  await page.reload();
  await expect(row).toContainText("CA APPROVED");
  await expect(row.getByTitle("Approve Settlement Match")).toHaveCount(0);
  await expect(statusTab(page, "Suggested", 0)).toBeVisible();
  expect(await getRecord(request, UTR.suggested)).toMatchObject({ match_status: "MATCHED", human_action: "APPROVED" });
  expect(await getStatus(request)).toMatchObject({ matched_count: 3, suggested_count: 0 });
});

test("Undo reverts the approval in the database, not only on screen", async ({ page, request }) => {
  await openDashboard(page);
  const row = ledgerRow(page, UTR.suggested);

  await clickAndWaitForApi(page, row.getByTitle("Approve Settlement Match"), /\/approve$/);
  await expect(page.getByText(`Approved settlement match for ${UTR.suggested}`)).toBeVisible();
  await clickAndWaitForApi(page, page.getByRole("button", { name: "Undo", exact: true }), /\/revert$/);
  await expect(row).toContainText("98% SUGGESTED");

  await page.reload();
  await expect(row).toContainText("98% SUGGESTED");
  await expect(row.getByTitle("Approve Settlement Match")).toBeVisible();
  await expect(statusTab(page, "Suggested", 1)).toBeVisible();
  const record = await getRecord(request, UTR.suggested);
  expect(record).toMatchObject({ match_status: "SUGGESTED", human_action: null });
  // Both decisions stay on the audit note.
  expect(record.diagnostic_note).toContain("[Approved by CA]");
  expect(record.diagnostic_note).toContain("[Reverted by CA]");
  expect(await getStatus(request)).toMatchObject({ matched_count: 2, suggested_count: 1 });
});
