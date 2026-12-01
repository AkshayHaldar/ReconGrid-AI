import { FeeWaterfall, FeeWaterfallStage, WaterfallSegmentId } from "./types";
import { formatDecimalINR } from "./formatters";

/** Display strings of one server amount. No arithmetic happens on the client. */
function figures(amount: string, shareOfGross: string) {
  return {
    formattedAmount: formatDecimalINR(amount),
    shareOfGross,
    isPositive: !amount.startsWith("-") && /[1-9]/.test(amount),
  };
}

/** The waterfall cards, in order, for the server's full-batch figures. */
export function buildWaterfallStages(w: FeeWaterfall): FeeWaterfallStage[] {
  const hasGross = figures(w.gross_volume, "").isPositive;
  return [
    {
      id: "GROSS",
      label: "Gross Settlement Volume",
      shortLabel: "Gross GMV",
      ...figures(w.gross_volume, hasGross ? "100.00" : "0.00"),
      transactionCount: w.stage_counts.gross_volume,
      color: {
        bg: "bg-slate-900/60",
        border: "border-slate-700/80",
        text: "text-slate-200",
        hoverBg: "hover:bg-slate-800/80",
        barBg: "bg-slate-500",
        badgeBg: "bg-slate-950/80 text-slate-300 border-slate-700",
      },
      description:
        "Total gross transaction volume processed before payment gateway fees and statutory tax withholdings",
    },
    {
      id: "MDR_FEE",
      label: "MDR Gateway Fee",
      shortLabel: "MDR",
      ...figures(w.mdr_fees, w.share_of_gross.mdr_fees),
      transactionCount: w.stage_counts.mdr_fees,
      color: {
        bg: "bg-indigo-950/40",
        border: "border-indigo-800/60",
        text: "text-indigo-300",
        hoverBg: "hover:bg-indigo-900/50",
        barBg: "bg-indigo-500",
        badgeBg: "bg-indigo-950/80 text-indigo-300 border-indigo-700",
      },
      description:
        "Merchant Discount Rate processing fee charged by Razorpay on settled card/UPI transactions",
    },
    {
      id: "GST_TAX",
      label: "GST on Gateway Fee",
      shortLabel: "GST on fee",
      ...figures(w.gst_on_fees, w.share_of_gross.gst_on_fees),
      transactionCount: w.stage_counts.gst_on_fees,
      color: {
        bg: "bg-amber-950/40",
        border: "border-amber-800/60",
        text: "text-amber-300",
        hoverBg: "hover:bg-amber-900/50",
        barBg: "bg-amber-500",
        badgeBg: "bg-amber-950/80 text-amber-300 border-amber-700",
      },
      description:
        "18% Goods & Services Tax statutory levy applied directly onto payment gateway processing charges",
    },
    {
      id: "TDS_194O",
      label: "Section 194-O TDS",
      shortLabel: "TDS (194-O)",
      ...figures(w.tds_194o, w.share_of_gross.tds_194o),
      transactionCount: w.stage_counts.tds_194o,
      color: {
        bg: "bg-violet-950/40",
        border: "border-violet-800/60",
        text: "text-violet-300",
        hoverBg: "hover:bg-violet-900/50",
        barBg: "bg-violet-500",
        badgeBg: "bg-violet-950/80 text-violet-300 border-violet-700",
      },
      description:
        "1% Tax Deducted at Source on gross e-commerce marketplace payouts mandated under Section 194-O",
    },
    {
      id: "REFUNDS",
      label: "Refund Deductions",
      shortLabel: "Refunds",
      ...figures(w.refund_deductions, w.share_of_gross.refund_deductions),
      transactionCount: w.stage_counts.refund_deductions,
      color: {
        bg: "bg-rose-950/40",
        border: "border-rose-800/60",
        text: "text-rose-300",
        hoverBg: "hover:bg-rose-900/50",
        barBg: "bg-rose-500",
        badgeBg: "bg-rose-950/80 text-rose-300 border-rose-700",
      },
      description:
        "Customer refunds recovered by the gateway from the settlements in this batch",
    },
    {
      id: "NET_CREDIT",
      label: "Net Bank Inflow",
      shortLabel: "Net Inflow",
      rateLabel: "Net",
      ...figures(w.net_bank_inflow, w.share_of_gross.net_bank_inflow),
      transactionCount: w.stage_counts.net_bank_inflow,
      color: {
        bg: "bg-emerald-950/40",
        border: "border-emerald-800/60",
        text: "text-emerald-300",
        hoverBg: "hover:bg-emerald-900/50",
        barBg: "bg-emerald-500",
        badgeBg: "bg-emerald-950/80 text-emerald-300 border-emerald-700",
      },
      description:
        "Bank credits less debits of every ledger row linked to a settlement, resolved or not",
    },
  ];
}

/**
 * The stage filter after a card is clicked: the card's own rows, or none when it was already selected.
 * The server applies it (`waterfall_stage`), so the ledger lists the same rows the card counts and sums.
 */
export function stageAfterClick(
  active: WaterfallSegmentId | null,
  clicked: WaterfallSegmentId
): WaterfallSegmentId | null {
  return active === clicked ? null : clicked;
}
