export type MatchStatus =
  | "MATCHED"
  | "SUGGESTED"
  | "CONFLICT"
  | "EXCEPTION"
  | "PENDING_SETTLEMENT_DATA";

export type MatchTier = "TIER_0" | "TIER_1" | "TIER_2" | "TIER_3" | "MANUAL";

export type DiagnosticType =
  | "EXACT_MATCH"
  | "FEE_DEDUCTION"
  | "TDS_194O_DEDUCTION"
  | "BATCHED_SETTLEMENT"
  | "REFUND_ADJUSTED"
  | "DISPUTE_HOLDBACK"
  | "ADJUSTMENT_DEDUCTION"
  | "FX_ADJUSTED"
  | "REVERSAL"
  | "UNRESOLVED"
  | "PENDING_SETTLEMENT"
  | "DATE_AMOUNT_FALLBACK"
  | "FUZZY_MATCH";

export interface SettlementAdjustment {
  adjustment_id: string;
  type: string;
  /** Positive is money withheld from the payout, negative is money returned. */
  amount: string;
  status: string;
  payment_id?: string | null;
}

export interface ReconciliationRecordItem {
  id: string;
  batch_id: string;
  bank_tx_id: string;
  date: string;
  bank_utr: string | null;
  bank_description: string;
  bank_amount: string;
  bank_direction: "CREDIT" | "DEBIT";

  rzp_settlement_db_id?: string | null;
  rzp_settlement_id?: string | null;
  rzp_amount?: string | null;
  rzp_gross_amount?: string | null;
  rzp_fees?: string | null;
  rzp_tax?: string | null;
  rzp_utr?: string | null;

  match_status: MatchStatus;
  match_tier: MatchTier;
  confidence_score?: number | null;
  delta_amount: string;
  diagnostic_type: DiagnosticType;
  diagnostic_note: string;
  matched_at: string;
  human_action?: string | null;
  rzp_adjustments?: SettlementAdjustment[];

  raw_csv_row?: Record<string, any> | null;
  raw_rzp_payload?: Record<string, any> | null;
}

export interface ReconciliationStatus {
  batch_id: string;
  total_records: number;
  matched_count: number;
  suggested_count: number;
  conflict_count: number;
  exception_count: number;
  pending_count?: number;
  match_rate_percentage: number;
  total_ingested_amount: string;
  total_reconciled_amount: string;
  total_exception_amount: string;
  total_pending_amount?: string;
  total_credit_amount?: string;
  total_debit_amount?: string;
  net_ingested_amount?: string;
  total_suggested_amount?: string;
  total_conflict_amount?: string;
  total_unresolved_variance?: string;
  is_in_balance?: boolean;
  last_reconciled_at?: string | null;
  /** Month-end close sign-off. A locked batch is read-only (the API answers 423 to writes). */
  is_locked?: boolean;
  locked_at?: string | null;
  locked_by?: string | null;
  lock_note?: string | null;
}

export interface PreflightCheck {
  id: string;
  label: string;
  passed: boolean;
  detail: string;
}

export interface PreflightResult {
  can_lock: boolean;
  checks: PreflightCheck[];
  unresolved_variance: string;
}

export interface BatchLockStatus {
  batch_id: string;
  is_locked: boolean;
  locked_at?: string | null;
  locked_by?: string | null;
  lock_note?: string | null;
  closing_totals?: Record<string, string | number> | null;
  /** Live pre-flight checklist; null once the batch is locked. */
  preflight?: PreflightResult | null;
}

export interface QaAskResponse {
  query: string;
  answer: string;
  source_record_id: string | null;
  source_settlement_id: string | null;
  source_bank_utr: string | null;
  guardrail_rejected: boolean;
  retrieved_data?: Record<string, any> | null;
  asked_at: string;
}

export interface ApiResponse<T> {
  success: boolean;
  data: T;
  error?: {
    code: string;
    message: string;
    details?: any;
  } | null;
}

export interface BankAccount {
  id: string;
  name: string;
  bank_name: string;
  account_number_last4: string;
  ifsc?: string | null;
  is_default: boolean;
  is_active: boolean;
}

export type WaterfallSegmentId =
  | "GROSS"
  | "MDR_FEE"
  | "GST_TAX"
  | "TDS_194O"
  | "REFUNDS"
  | "NET_CREDIT";

type WaterfallDeductionKey = "mdr_fees" | "gst_on_fees" | "tds_194o" | "refund_deductions";

/** GET /reconciliation/{batch}/waterfall. Amounts and shares are decimal strings computed by the server. */
export interface FeeWaterfall {
  batch_id: string;
  total_records: number;
  settlement_count: number;
  gross_volume: string;
  mdr_fees: string;
  gst_on_fees: string;
  tds_194o: string;
  refund_deductions: string;
  expected_net_inflow: string;
  net_bank_inflow: string;
  variance: string;
  is_in_balance: boolean;
  unresolved_records: number;
  unlinked_records: number;
  unlinked_bank_inflow: string;
  stage_counts: Record<WaterfallDeductionKey | "gross_volume" | "net_bank_inflow", number>;
  share_of_gross: Record<WaterfallDeductionKey | "net_bank_inflow", string>;
}

export interface FeeWaterfallStage {
  id: WaterfallSegmentId;
  label: string;
  shortLabel: string;
  rateLabel?: string;
  formattedAmount: string;
  shareOfGross: string;
  /** Above zero, so the stage gets a slice of the stacked bar. */
  isPositive: boolean;
  /** Ledger rows behind the amount; clicking the stage filters the ledger to exactly these rows. */
  transactionCount: number;
  color: {
    bg: string;
    border: string;
    text: string;
    hoverBg: string;
    barBg: string;
    badgeBg: string;
  };
  description: string;
}

export interface TdsDeviation {
  settlement_id: string;
  gross_amount: string;
  expected_tds: string;
  actual_tds: string;
  difference: string;
  note: string;
}

export interface TaxSchedule {
  batch_id: string;
  settlement_count: number;
  gross_volume: string;
  expected_tds: string;
  actual_tds: string;
  mdr_fees: string;
  gst_on_fees: string;
  cgst: string;
  sgst: string;
  igst: string;
  tds_deviations: TdsDeviation[];
  tds_unverifiable: number;
}

export type GatewayPulseStatus = "live" | "idle" | "warning";

export interface GatewayHealth {
  status: GatewayPulseStatus;
  last_verified_at: string | null;
  last_rejected_at: string | null;
  last_rejection_reason: "INVALID_SIGNATURE" | "MALFORMED_PAYLOAD" | null;
  message: string;
}

export type WebhookSignatureStatus = "VALID" | "INVALID" | "MALFORMED";
export type WebhookIngestionStatus = "RECONCILIATION_TRIGGERED" | "IGNORED" | "FAILED" | "REJECTED";

export interface WebhookEventItem {
  event_id: string;
  event_type: string;
  received_at: string;
  settlement_id: string | null;
  utr: string | null;
  signature_status: WebhookSignatureStatus;
  ingestion_status: WebhookIngestionStatus;
  processing_status: string;
  payload: Record<string, unknown>;
}
