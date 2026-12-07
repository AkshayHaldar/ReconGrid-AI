import { createHmac, randomUUID } from "node:crypto";
import { readFileSync } from "node:fs";
import path from "node:path";
import { APIRequestContext, expect } from "@playwright/test";
import type { ReconciliationRecordItem, ReconciliationStatus } from "../../src/lib/types";

const FIXTURES = path.join(__dirname, "..", "fixtures");
export const STATEMENT_CSV = path.join(FIXTURES, "bank_statement_messy.csv");
const SETTLEMENTS_CSV = path.join(FIXTURES, "razorpay_settlements.csv");
const WEBHOOK_SECRET = "e2e-webhook-secret"; // matches support/start-api.mjs

/**
 * What the two fixtures produce. Worked out by hand from the CSV amounts:
 * matched 48,820 + 97,640; suggested 29,292; conflict 2 x 19,528; exceptions 18,450 + 59 (debit).
 * The eighth data row has an unreadable amount and is reported, not imported.
 *
 * The ₹59 bank charge is dated more than 3 days from every settlement on purpose. Closer than that, the
 * engine's date fallback currently suggests such a small debit as a match for a much larger settlement.
 */
export const UTR = {
  exactNeft: "N296250485376",
  exactCms: "CMS918273645012",
  shared: "CMS555000111222", // two bank rows claim one settlement
  suggested: "260876543210", // substring of the settlement UTR AX260876543210
  unknown: "ICIC009283921099",
} as const;

/** Demo reset removes the default batch and every test-mode settlement. */
export async function resetData(request: APIRequestContext) {
  const response = await request.post("/api/v1/demo/reset?batch_id=default");
  expect(response.ok(), await response.text()).toBeTruthy();
}

/** Delivers the settlements as signed Razorpay webhooks and waits until each one is processed. */
export async function seedSettlements(request: APIRequestContext) {
  const [, ...lines] = readFileSync(SETTLEMENTS_CSV, "utf8").trim().split("\n");
  for (const line of lines) {
    const [id, utr, amount, fees, tax, createdAt] = line.trim().split(",");
    const eventId = `evt_e2e_${randomUUID()}`;
    const body = JSON.stringify({
      id: eventId,
      event: "settlement.processed",
      payload: {
        settlement: {
          entity: {
            id,
            utr,
            amount: Number(amount),
            fees: Number(fees),
            tax: Number(tax),
            status: "processed",
            created_at: Date.parse(createdAt) / 1000,
          },
        },
      },
    });
    const response = await request.post("/api/v1/webhooks/razorpay", {
      headers: {
        "Content-Type": "application/json",
        "X-Razorpay-Signature": createHmac("sha256", WEBHOOK_SECRET).update(body).digest("hex"),
      },
      data: Buffer.from(body),
    });
    expect(response.ok(), await response.text()).toBeTruthy();
    // Reconciliation runs after the response, so wait for it before sending the next one.
    await expect
      .poll(async () => {
        const recent = await (await request.get("/api/v1/webhooks/recent?limit=50")).json();
        return recent.data.find((event: { event_id: string }) => event.event_id === eventId)?.processing_status;
      })
      .toBe("PROCESSED");
  }
}

/** Uploads the statement through the API, for tests that are not about the upload screen. */
export async function uploadStatement(request: APIRequestContext) {
  const response = await request.post("/api/v1/bank/upload", {
    multipart: {
      batch_id: "default",
      file: { name: "bank_statement_messy.csv", mimeType: "text/csv", buffer: readFileSync(STATEMENT_CSV) },
    },
  });
  expect(response.ok(), await response.text()).toBeTruthy();
  expect((await response.json()).data.inserted_count).toBe(7);
}

/** Reads the status straight from the backend, which reads the database. */
export async function getStatus(request: APIRequestContext): Promise<ReconciliationStatus> {
  const response = await request.get("/api/v1/reconciliation/default/status");
  expect(response.ok()).toBeTruthy();
  return (await response.json()).data;
}

export async function getRecords(request: APIRequestContext): Promise<ReconciliationRecordItem[]> {
  const response = await request.get("/api/v1/reconciliation/default/records?page_size=200");
  expect(response.ok()).toBeTruthy();
  return (await response.json()).data.records;
}

/** The one active record whose bank narration contains `text`. */
export async function getRecord(request: APIRequestContext, text: string): Promise<ReconciliationRecordItem> {
  const matches = (await getRecords(request)).filter(
    (record) => record.bank_description.includes(text) || record.bank_utr === text,
  );
  expect(matches, `records matching ${text}`).toHaveLength(1);
  return matches[0];
}

/** Money strings ("233317.00", "₹ 2,33,317.00") as integer paise, so sums are exact. */
export function paise(value: string | number): number {
  const cleaned = String(value).replace(/[^0-9.-]/g, "");
  expect(cleaned, `not an amount: ${value}`).not.toBe("");
  return Math.round(Number(cleaned) * 100);
}
