import { readFile } from "node:fs/promises";
import type { Download, Page } from "@playwright/test";
import { paise, resetData, seedSettlements, uploadStatement, UTR } from "./support/seed";
import { expect, openDashboard, test } from "./support/test";
import { unzip } from "./support/zip";

test.beforeEach(async ({ page, request }) => {
  await resetData(request);
  await seedSettlements(request);
  await uploadStatement(request);
  await openDashboard(page);
});

/** The export buttons use window.open, so the download can belong to the page or to the tab it opens. */
async function download(page: Page, click: () => Promise<void>, filename: string): Promise<Buffer> {
  const started = new Promise<Download>((resolve) => {
    page.once("download", resolve);
    page.context().once("page", (popup) => popup.once("download", resolve));
  });
  await click();
  const file = await started;
  expect(file.suggestedFilename()).toBe(filename);
  expect(await file.failure()).toBeNull();
  const content = await readFile(await file.path());
  expect(content.length).toBeGreaterThan(0);
  return content;
}

/** Minimal RFC 4180 reader: quoted fields may hold commas, quotes and line breaks. */
function parseCsv(text: string): string[][] {
  const rows: string[][] = [[]];
  const field = /("(?:[^"]|"")*"|[^,\r\n]*)(,|\r?\n|$)/g;
  let match: RegExpExecArray | null;
  while (field.lastIndex < text.length && (match = field.exec(text))) {
    const [, raw, separator] = match;
    rows[rows.length - 1].push(raw.startsWith('"') ? raw.slice(1, -1).replace(/""/g, '"') : raw);
    if (separator !== "," && field.lastIndex < text.length) rows.push([]);
  }
  return rows;
}

test("CSV export downloads one audit row per bank transaction", async ({ page }) => {
  const content = await download(
    page,
    () => page.getByRole("button", { name: "Export Audit CSV" }).click(),
    "recongrid_audit_default.csv",
  );
  const [header, ...rows] = parseCsv(content.toString("utf8"));
  expect(header).toHaveLength(16);
  expect(header.slice(0, 5)).toEqual(["Date", "Direction", "Bank Description", "Bank UTR", "Bank Amount (INR)"]);
  expect(rows).toHaveLength(7);
  for (const row of rows) expect(row).toHaveLength(header.length);
  const column = (name: string) => rows.map((row) => row[header.indexOf(name)]);
  expect(column("Bank Amount (INR)").reduce((sum, amount) => sum + paise(amount), 0)).toBe(paise("233317.00"));
  expect(column("Bank UTR")).toEqual(expect.arrayContaining(Object.values(UTR)));
  expect(column("Match Status").sort()).toEqual([
    "CONFLICT",
    "CONFLICT",
    "EXCEPTION",
    "EXCEPTION",
    "MATCHED",
    "MATCHED",
    "SUGGESTED",
  ]);
});

test("Excel export downloads a workbook with the matched and exception rows", async ({ page }) => {
  const content = await download(
    page,
    async () => {
      await page.getByRole("button", { name: "Export Excel (.xlsx)" }).click();
      await page.getByRole("dialog").getByRole("button", { name: "Download Excel (.xlsx)" }).click();
    },
    "recongrid_audit_default.xlsx",
  );
  const entries = unzip(content);
  // Cell values per sheet, keyed by sheet name. Strings may be inline or shared.
  const sheets = await page.evaluate((files): Record<string, string[][]> => {
    const xml = (name: string) => new DOMParser().parseFromString(files[name] ?? "<empty/>", "application/xml");
    const all = (node: Document | Element, tag: string) => Array.from(node.getElementsByTagName(tag));
    const shared = all(xml("xl/sharedStrings.xml"), "si").map((item) => item.textContent ?? "");
    return Object.fromEntries(
      all(xml("xl/workbook.xml"), "sheet").map((sheet, index) => [
        sheet.getAttribute("name"),
        all(xml(`xl/worksheets/sheet${index + 1}.xml`), "row").map((row) =>
          all(row, "c").map((cell) =>
            cell.getAttribute("t") === "s" ? shared[Number(cell.textContent)] : (cell.textContent ?? ""),
          ),
        ),
      ]),
    );
  }, entries);

  expect(Object.keys(sheets)).toEqual(["Executive Summary", "Reconciled Ledger", "Exceptions & Discrepancies"]);
  const dataRows = (name: string) => sheets[name].slice(1).filter((row) => /^\d{4}-\d{2}-\d{2}$/.test(row[0]));
  const ledger = dataRows("Reconciled Ledger");
  expect(ledger.map((row) => row[1]).sort()).toEqual([UTR.exactCms, UTR.exactNeft]);
  expect(ledger.reduce((sum, row) => sum + paise(row[3]), 0)).toBe(paise("146460.00"));
  // The exceptions tab holds conflicts as well as exceptions, two of each here.
  const problems = dataRows("Exceptions & Discrepancies");
  expect(problems).toHaveLength(4);
  expect(problems.reduce((sum, row) => sum + paise(row[3]), 0)).toBe(paise("57565.00"));
});

test("Tally export downloads one balanced journal voucher per matched settlement", async ({ page }) => {
  const content = await download(
    page,
    async () => {
      await page.getByRole("button", { name: "Export to Tally (XML)" }).click();
      await page.getByRole("dialog").getByRole("button", { name: "Confirm & Download XML" }).click();
    },
    "reconciliation_tally_vouchers.xml",
  );
  const tally = await page.evaluate((source) => {
    const document = new DOMParser().parseFromString(source, "application/xml");
    const text = (node: Element, tag: string) => node.getElementsByTagName(tag)[0]?.textContent ?? "";
    return {
      root: document.documentElement.nodeName,
      broken: document.getElementsByTagName("parsererror").length,
      vouchers: Array.from(document.getElementsByTagName("VOUCHER")).map((voucher) => ({
        number: text(voucher, "VOUCHERNUMBER"),
        amounts: Array.from(voucher.getElementsByTagName("ALLLEDGERENTRIES.LIST")).map((entry) =>
          text(entry, "AMOUNT"),
        ),
      })),
    };
  }, content.toString("utf8"));

  expect(tally).toMatchObject({ root: "ENVELOPE", broken: 0 });
  const vouchers = tally.vouchers.sort((a, b) => a.number.localeCompare(b.number));
  // Bank, gateway charge and GST are debits (negative in Tally); gross is the credit.
  expect(vouchers).toEqual([
    { number: "setl_e2eExact0001", amounts: ["-48820.00", "-1000.00", "-180.00", "50000.00"] },
    { number: "setl_e2eExact0002", amounts: ["-97640.00", "-2000.00", "-360.00", "100000.00"] },
  ]);
  for (const voucher of vouchers) expect(voucher.amounts.reduce((sum, amount) => sum + paise(amount), 0)).toBe(0);
});
