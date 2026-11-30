"use client";

import React, { useState } from "react";
import {
  CheckCircle2,
  AlertTriangle,
  Receipt,
  Layers,
  Filter,
  X,
} from "lucide-react";
import { DiagnosticType, FeeWaterfall, FeeWaterfallStage, WaterfallSegmentId } from "@/lib/types";
import { buildWaterfallStages } from "@/lib/waterfall";
import { formatDecimalINR } from "@/lib/formatters";

interface FeeWaterfallBarProps {
  /** Full-batch figures from the server; null while loading or after a failed load. */
  waterfall: FeeWaterfall | null;
  failed?: boolean;
  onRetry?: () => void;
  activeDiagnostic?: DiagnosticType | "ALL" | string;
  activeTab?: string;
  onSelectDiagnostic?: (diagnostic: DiagnosticType | "ALL") => void;
  onFilterTab?: (tab: string) => void;
}

const rows = (count: number) => (count === 1 ? "1 row" : `${count} rows`);

/** Why the badge is not green: the money differs, or rows are still open. */
function describeImbalance(w: FeeWaterfall): string {
  if (/[1-9]/.test(w.variance)) {
    const side = w.variance.startsWith("-") ? "over" : "short of";
    return `Variance: ${formatDecimalINR(w.variance.replace("-", ""))} ${side} expected`;
  }
  if (w.unresolved_records > 0) return `No variance, ${rows(w.unresolved_records)} unresolved`;
  return `No variance, ${rows(w.unlinked_records)} without a settlement`;
}

export const FeeWaterfallBar: React.FC<FeeWaterfallBarProps> = ({
  waterfall,
  failed = false,
  onRetry,
  activeDiagnostic = "ALL",
  activeTab = "ALL",
  onSelectDiagnostic,
  onFilterTab,
}) => {
  const [hoveredStageId, setHoveredStageId] = useState<WaterfallSegmentId | null>(null);

  if (!waterfall) {
    return (
      <div
        className="fin-card rounded-lg p-3.5 border border-[#1e222d] text-[11px] font-mono text-neutral-400 flex items-center gap-3"
        aria-label="Fee and Tax Waterfall Breakdown"
        role={failed ? "alert" : "status"}
      >
        <Receipt className="w-3.5 h-3.5 shrink-0" />
        <span>{failed ? "Fee & tax waterfall could not be loaded." : "Loading fee & tax waterfall..."}</span>
        {failed && (
          <button onClick={onRetry} className="underline text-amber-300 cursor-pointer">
            Retry
          </button>
        )}
      </div>
    );
  }
  if (waterfall.total_records === 0) {
    return null;
  }

  const stages = buildWaterfallStages(waterfall);

  // Handle segment click to filter the ledger table below
  const handleStageClick = (stage: FeeWaterfallStage) => {
    if (stage.id === "GROSS") {
      onSelectDiagnostic?.("ALL");
      onFilterTab?.("ALL");
    } else if (stage.id === "NET_CREDIT") {
      onSelectDiagnostic?.("ALL");
      onFilterTab?.("MATCHED");
    } else if (stage.diagnosticFilter) {
      // Toggle off if already selected
      if (activeDiagnostic === stage.diagnosticFilter) {
        onSelectDiagnostic?.("ALL");
      } else {
        onSelectDiagnostic?.(stage.diagnosticFilter);
      }
    }
  };

  const isStageActive = (stage: FeeWaterfallStage): boolean => {
    if (stage.id === "GROSS") {
      return activeDiagnostic === "ALL" && activeTab === "ALL";
    }
    if (stage.id === "NET_CREDIT") {
      return activeTab === "MATCHED" && activeDiagnostic === "ALL";
    }
    return activeDiagnostic === stage.diagnosticFilter;
  };

  // Stacked bar: Net Bank Inflow first, then each deduction, sized by its share of gross.
  const stackedSlices = [stages[stages.length - 1], ...stages.slice(1, -1)].filter((s) => s.isPositive);

  const hoveredStage = hoveredStageId
    ? stages.find((s) => s.id === hoveredStageId)
    : null;

  return (
    <div
      className="fin-card rounded-lg p-3.5 shadow-xs border border-[#1e222d] space-y-3 font-sans transition-all"
      aria-label="Fee and Tax Waterfall Breakdown"
    >
      {/* Header with Title, Statutory Rates, and Trial Balance In-Balance Badge */}
      <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-2.5 pb-2.5 border-b border-[#1e222d]">
        <div className="flex items-start sm:items-center gap-2">
          <div className="w-7 h-7 rounded bg-indigo-950/60 border border-indigo-800/60 flex items-center justify-center shrink-0 text-indigo-300">
            <Receipt className="w-3.5 h-3.5" />
          </div>
          <div>
            <div className="flex items-center gap-2 flex-wrap">
              <h4 className="text-xs font-semibold text-neutral-100 uppercase tracking-wide">
                Fee & Tax Waterfall Deduction Breakdown
              </h4>
              <span className="text-[10px] font-mono px-1.5 py-0.5 rounded bg-neutral-800 border border-neutral-700 text-neutral-300">
                Institutional Audit
              </span>
            </div>
            <p className="text-[11px] text-neutral-400 font-sans mt-0.5">
              Whole batch: {waterfall.total_records} ledger rows, {waterfall.settlement_count} settlements. Table
              filters and dates do not change these figures.
            </p>
          </div>
        </div>

        {/* Trial Balance In-Balance Badge */}
        <div className="flex items-center gap-2 shrink-0 self-start sm:self-center">
          {waterfall.is_in_balance ? (
            <div
              className="flex items-center gap-1.5 px-2.5 py-1 rounded bg-emerald-950/60 border border-emerald-800/70 text-emerald-300 text-[11px] font-mono font-medium shadow-xs"
              title="Gross - Deductions equals Net Bank Inflow and every row is settled"
            >
              <CheckCircle2 className="w-3.5 h-3.5 text-emerald-400 shrink-0" />
              <span>Waterfall: In Balance (₹0.00 Variance)</span>
            </div>
          ) : (
            <div
              className="flex items-center gap-1.5 px-2.5 py-1 rounded bg-amber-950/60 border border-amber-800/70 text-amber-300 text-[11px] font-mono font-medium shadow-xs"
              title={`Expected ${formatDecimalINR(waterfall.expected_net_inflow)}, bank ${formatDecimalINR(
                waterfall.net_bank_inflow
              )}`}
            >
              <AlertTriangle className="w-3.5 h-3.5 text-amber-400 shrink-0" />
              <span>{describeImbalance(waterfall)}</span>
            </div>
          )}

          {activeDiagnostic !== "ALL" && (
            <button
              onClick={() => onSelectDiagnostic?.("ALL")}
              className="flex items-center gap-1 px-2 py-1 rounded bg-neutral-800 hover:bg-neutral-700 text-neutral-300 text-[10px] font-mono border border-neutral-700 transition cursor-pointer"
              title="Reset waterfall filter"
            >
              <X className="w-3 h-3" />
              <span>Reset Filter</span>
            </button>
          )}
        </div>
      </div>

      {/* Mathematical Decomposition Cards */}
      <div className="grid grid-cols-2 md:grid-cols-3 xl:grid-cols-6 gap-2 pt-0.5">
        {stages.map((stage) => {
          const active = isStageActive(stage);
          const isDeduction = stage.id !== "GROSS" && stage.id !== "NET_CREDIT";
          const isResult = stage.id === "NET_CREDIT";

          return (
            <div
              key={stage.id}
              onClick={() => handleStageClick(stage)}
              onMouseEnter={() => setHoveredStageId(stage.id)}
              onMouseLeave={() => setHoveredStageId(null)}
              role="button"
              tabIndex={0}
              onKeyDown={(e) => {
                if (e.key === "Enter" || e.key === " ") {
                  e.preventDefault();
                  handleStageClick(stage);
                }
              }}
              className={`relative rounded-lg p-2.5 border transition-all cursor-pointer select-none ${
                stage.color.bg
              } ${
                active
                  ? "ring-2 ring-indigo-400 border-indigo-400 shadow-md"
                  : stage.color.border
              } ${stage.color.hoverBg}`}
              title={`${stage.label}: Click to filter transactions`}
            >
              {/* Header Label and Statutory Operator */}
              <div className="flex items-center justify-between gap-1 mb-1 text-[10px] font-mono">
                <span className={`font-semibold truncate ${stage.color.text}`}>
                  {isDeduction && "− "}
                  {isResult && "= "}
                  {stage.shortLabel}
                </span>
                {stage.rateLabel && (
                  <span
                    className={`text-[9px] px-1 py-0.2 rounded border font-mono font-medium ${stage.color.badgeBg}`}
                  >
                    {stage.rateLabel}
                  </span>
                )}
              </div>

              {/* Absolute Rupee Value */}
              <div
                className={`text-sm sm:text-base font-bold font-mono font-tabular tracking-tight ${stage.color.text}`}
              >
                {stage.formattedAmount}
              </div>

              {/* Metadata: Percent of Gross & Count */}
              <div className="mt-1.5 flex items-center justify-between text-[10px] text-neutral-400 font-mono pt-1 border-t border-white/5">
                <span>{stage.shareOfGross}% gross</span>
                <span className="truncate">{stage.transactionCount} txns</span>
              </div>
            </div>
          );
        })}
      </div>

      {/* Horizontal Stacked Waterfall Bar with Proportional Fintech Color Segments */}
      <div className="space-y-1.5 pt-1">
        <div className="flex items-center justify-between text-[10px] font-mono text-neutral-400">
          <div className="flex items-center gap-1.5">
            <Layers className="w-3 h-3 text-neutral-500" />
            <span>Settlement Capital Conservation Bar</span>
          </div>
          <div className="text-[10px] text-neutral-400 font-mono hidden sm:flex items-center gap-3">
            {stackedSlices.map((stage) => (
              <span key={stage.id} className="flex items-center gap-1">
                <span className={`w-2 h-2 rounded-full ${stage.color.barBg}`}></span>
                {stage.shortLabel} ({stage.shareOfGross}%)
              </span>
            ))}
          </div>
        </div>

        {/* Stacked Proportional Bar */}
        <div
          className="w-full bg-[#0c0e12] rounded h-3.5 flex overflow-hidden p-0.5 border border-[#1e222d] gap-0.5"
          role="progressbar"
          aria-label="Settlement capital conservation distribution"
        >
          {stackedSlices.map((stage) => {
            const active = isStageActive(stage);
            return (
              <div
                key={stage.id}
                style={{ width: `${stage.shareOfGross}%` }}
                onClick={() => handleStageClick(stage)}
                onMouseEnter={() => setHoveredStageId(stage.id)}
                onMouseLeave={() => setHoveredStageId(null)}
                role="button"
                tabIndex={0}
                onKeyDown={(e) => {
                  if (e.key === "Enter" || e.key === " ") {
                    e.preventDefault();
                    handleStageClick(stage);
                  }
                }}
                className={`${stage.color.barBg} min-w-[4px] hover:brightness-125 transition-all rounded-xs cursor-pointer relative ${
                  active ? "ring-2 ring-white" : ""
                }`}
                aria-label={`${stage.label}: ${stage.formattedAmount}`}
              />
            );
          })}
        </div>
      </div>

      {waterfall.unlinked_records > 0 && (
        <p className="text-[11px] text-neutral-400 font-mono">
          Not in this waterfall: {rows(waterfall.unlinked_records)} with no settlement (net{" "}
          {formatDecimalINR(waterfall.unlinked_bank_inflow)}).
        </p>
      )}

      {/* Interactive Tooltip Card on Hover / Selection */}
      {hoveredStage && (
        <div className="bg-[#12151c] border border-indigo-900/50 rounded-md p-2.5 flex flex-col sm:flex-row items-start sm:items-center justify-between text-xs font-sans gap-2 animate-in fade-in duration-150">
          <div className="flex items-center gap-2.5">
            <div className="w-2 h-2 rounded-full shrink-0 bg-indigo-400" />
            <div>
              <div className="flex items-center gap-2">
                <span className="font-semibold text-neutral-100">
                  {hoveredStage.label}
                </span>
                {hoveredStage.rateLabel && (
                  <span className="text-[10px] font-mono px-1 rounded bg-indigo-950 text-indigo-300 border border-indigo-800">
                    {hoveredStage.rateLabel}
                  </span>
                )}
                <span className="text-neutral-400 font-mono text-[11px]">
                  • {hoveredStage.shareOfGross}% of Gross GMV
                </span>
              </div>
              <p className="text-[11px] text-neutral-400 mt-0.5">
                {hoveredStage.description}
              </p>
            </div>
          </div>

          <div className="flex items-center gap-3 self-end sm:self-center shrink-0">
            <div className="text-right">
              <div className="text-sm font-bold font-mono text-neutral-100">
                {hoveredStage.formattedAmount}
              </div>
              <div className="text-[10px] text-neutral-400 font-mono">
                {hoveredStage.transactionCount} transactions impacted
              </div>
            </div>
            <button
              onClick={() => handleStageClick(hoveredStage)}
              className="px-2.5 py-1 bg-indigo-600 hover:bg-indigo-500 text-white text-[11px] font-medium rounded flex items-center gap-1 transition cursor-pointer"
            >
              <Filter className="w-3 h-3" />
              <span>Filter</span>
            </button>
          </div>
        </div>
      )}
    </div>
  );
};
