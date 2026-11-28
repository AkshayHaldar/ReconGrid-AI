import { getApiBase } from "./api";

export interface FeeRule {
  name: string;
  mdr_rate: string;
  flat_fee: string;
}

export interface FeeProfile {
  batch_id: string;
  source: "batch" | "global" | "default";
  rules: FeeRule[];
  gst_rate: string;
  apply_tds_194o: boolean;
}

/** Moves the decimal point of a plain non-negative number without going through floating point. */
function shiftDecimal(value: string, places: number): string {
  const text = value.trim();
  if (!/^(\d+(\.\d*)?|\.\d+)$/.test(text)) throw new Error("Enter a number, for example 1.75");
  const [whole, fraction = ""] = text.split(".");
  const padding = "00000000";
  const digits = padding + whole + fraction + padding;
  const point = padding.length + whole.length + places;
  const head = digits.slice(0, point).replace(/^0+(?=\d)/, "");
  const tail = digits.slice(point).replace(/0+$/, "");
  return tail ? `${head}.${tail}` : head;
}

export const percentToRate = (percent: string): string => shiftDecimal(percent, -2);
export const rateToPercent = (rate: string): string => shiftDecimal(rate, 2);

async function request(batchId: string, init?: RequestInit): Promise<FeeProfile> {
  const url = `${getApiBase()}/reconciliation/${encodeURIComponent(batchId)}/fee-profile`;
  const res = await fetch(url, { cache: "no-store", ...init });
  const json = await res.json().catch(() => null);
  if (!res.ok || !json?.success) {
    const detail = json?.error?.details?.[0]?.msg;
    throw new Error(detail || json?.error?.message || "Fee profile request failed");
  }
  return json.data;
}

export const fetchFeeProfile = (batchId: string) => request(batchId);

export const saveFeeProfile = (batchId: string, rules: FeeRule[], applyTds: boolean, gstRate: string) =>
  request(batchId, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ rules, apply_tds_194o: applyTds, gst_rate: gstRate }),
  });
