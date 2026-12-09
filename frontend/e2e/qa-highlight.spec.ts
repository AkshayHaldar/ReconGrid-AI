import { getRecord, resetData, seedSettlements, uploadStatement, UTR } from "./support/seed";
import { clickAndWaitForApi, expect, ledgerRow, openDashboard, statusTab, test } from "./support/test";

test.beforeEach(async ({ request }) => {
  await resetData(request);
  await seedSettlements(request);
  await uploadStatement(request);
});

test("a UTR question to the assistant can highlight the cited row in the ledger", async ({ page, request }) => {
  const target = await getRecord(request, UTR.exactCms);

  await openDashboard(page);
  // Start on a filter that hides the row, so the jump has to bring it back.
  await statusTab(page, "Exceptions", 2).click();
  await expect(ledgerRow(page, UTR.unknown)).toBeVisible();
  await expect(ledgerRow(page, UTR.exactCms)).toHaveCount(0);

  await page.getByRole("button", { name: "Audit Assistant" }).click();
  await page.getByPlaceholder("Ask about UTR, order #, or fee calculation...").fill(`Explain UTR ${UTR.exactCms}`);
  const response = await clickAndWaitForApi(page, page.getByRole("button", { name: "Send Query" }), /\/qa\/ask$/);
  const answer = (await response.json()).data;
  expect(answer).toMatchObject({
    source_record_id: target.id,
    source_bank_utr: UTR.exactCms,
    source_settlement_id: "setl_e2eExact0002",
  });
  await expect(page.getByText(/Settlement setl_e2eExact0002 \(Gross: ₹ 1,00,000\.00\)/)).toBeVisible();

  await page.getByRole("button", { name: "Highlight in Ledger" }).click();
  const highlighted = page.locator("tr.citation-highlight");
  await expect(highlighted).toHaveCount(1);
  await expect(highlighted).toHaveAttribute("id", `record-${target.id}`);
  await expect(highlighted).toContainText(UTR.exactCms);
  await expect(highlighted).toBeInViewport();
  await expect(page.getByText("Showing from cited record.")).toBeVisible();

  // Clicking the backdrop (left of the panel) closes the assistant; the full ledger is one click away.
  await page.mouse.click(20, 360);
  await expect(page.getByRole("button", { name: "Send Query" })).toBeHidden();
  await page.getByRole("button", { name: "Return to first records" }).click();
  await expect(page.getByText("7 loaded of 7").first()).toBeVisible();
});
