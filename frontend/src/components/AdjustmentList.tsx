import React from "react";
import { formatINR } from "@/lib/formatters";
import type { SettlementAdjustment } from "@/lib/types";

/** Disputes and adjustments Razorpay applied to the matched payout. */
export const AdjustmentList: React.FC<{ items?: SettlementAdjustment[] }> = ({ items }) => {
  if (!items || items.length === 0) return null;
  return (
    <div className="mt-2 space-y-1" aria-label="Disputes and adjustments on this settlement">
      <div className="text-[10px] uppercase tracking-wider text-neutral-500">Disputes and adjustments</div>
      <ul className="space-y-1">
        {items.map((item) => {
          const returned = item.amount.startsWith("-");
          return (
            <li key={item.adjustment_id} className="flex flex-wrap justify-between gap-x-3 text-xs">
              <span className="text-neutral-300 break-all">
                {item.type === "dispute" ? "Dispute" : "Adjustment"} {item.adjustment_id} ({item.status})
              </span>
              <span className={returned ? "text-emerald-300" : "text-rose-300"}>
                {returned ? "+" : "-"}
                {formatINR(item.amount.replace(/^-/, ""))}
              </span>
            </li>
          );
        })}
      </ul>
    </div>
  );
};
