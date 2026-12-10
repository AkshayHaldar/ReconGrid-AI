import { getRecord, getStatus, resetData, seedSettlements, uploadStatement, UTR } from "./support/seed";
import { clickAndWaitForApi, expect, ledgerRow, openDashboard, statusTab, test } from "./support/test";

test.beforeEach(async ({ request }) => {
  await resetData(request);
  await seedSettlements(request);
  await uploadStatement(request);
});

test("resolving a conflict in the drawer displaces the competing row", async ({ page, request }) => {
  const branchA = await getRecord(request, "BRANCH A");
  const branchB = await getRecord(request, "BRANCH B");
  expect(branchA.match_status).toBe("CONFLICT");
  expect(branchB.match_status).toBe("CONFLICT");

  await openDashboard(page);
  await statusTab(page, "Conflicts", 2).click();
  await expect(ledgerRow(page, UTR.shared)).toHaveCount(2);

  // Open the drawer from row A but award the settlement to row B.
  await ledgerRow(page, "BRANCH A").getByRole("button", { name: "Resolve", exact: true }).click();
  const heading = page.getByRole("heading", { name: "Resolve Multi-Candidate Conflict" });
  const drawer = page.locator("div.fixed").filter({ has: heading });
  await expect(drawer).toContainText("Select Valid Bank Entry (2 Claimants)");
  await expect(drawer).toContainText("Contested Settlement: setl_e2eShared003");
  await drawer.getByText("CMS/555000111222/RAZORPAY/BRANCH B").click();
  const response = await clickAndWaitForApi(
    page,
    drawer.getByRole("button", { name: "Assign & Resolve" }),
    /\/resolve-conflict$/,
  );
  expect(response.url()).toContain(`/records/${branchB.id}/resolve-conflict`);
  await expect(heading).toBeHidden();

  const expectResolved = async () => {
    await expect(statusTab(page, "Conflicts", 0)).toBeVisible();
    await expect(statusTab(page, "Matched", 3)).toBeVisible();
    await expect(statusTab(page, "Exceptions", 3)).toBeVisible();
    await statusTab(page, "All Records", 7).click();
    await expect(ledgerRow(page, "BRANCH B")).toContainText("CA RESOLVED");
    await expect(ledgerRow(page, "BRANCH B")).toContainText("setl_e2eShared003");
    await expect(ledgerRow(page, "BRANCH A")).toContainText("EXCEPTION");
    await expect(ledgerRow(page, "BRANCH A")).not.toContainText("setl_e2eShared003");
  };
  await expectResolved();
  await page.reload();
  await expectResolved();

  expect(await getRecord(request, "BRANCH B")).toMatchObject({
    match_status: "MATCHED",
    human_action: "RESOLVED",
    rzp_settlement_id: "setl_e2eShared003",
  });
  const displaced = await getRecord(request, "BRANCH A");
  expect(displaced).toMatchObject({
    match_status: "EXCEPTION",
    human_action: "AUTO_DISPLACED",
    rzp_settlement_id: null,
  });
  expect(displaced.diagnostic_note).toContain("Settlement setl_e2eShared003 was manually allocated to bank row");
  expect(await getStatus(request)).toMatchObject({ conflict_count: 0, matched_count: 3, exception_count: 3 });
});
