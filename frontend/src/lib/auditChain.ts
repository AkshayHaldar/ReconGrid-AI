import { AuditChainResult } from "./types";

export interface AuditVerdict {
  label: "VERIFIED" | "COMPROMISED" | "NO RECORDS";
  badgeClass: string;
  /** An empty ledger that was not tampered with has nothing to put a certificate on. */
  canDownload: boolean;
}

export function auditVerdict(result: Pick<AuditChainResult, "tampered" | "total_records">): AuditVerdict {
  if (result.tampered) {
    return { label: "COMPROMISED", badgeClass: "text-red-300 bg-red-950/50 border-red-800/60", canDownload: true };
  }
  if (result.total_records === 0) {
    return { label: "NO RECORDS", badgeClass: "text-neutral-300 bg-neutral-900 border-neutral-700", canDownload: false };
  }
  return { label: "VERIFIED", badgeClass: "text-emerald-300 bg-emerald-950/50 border-emerald-800/60", canDownload: true };
}
