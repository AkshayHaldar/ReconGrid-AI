import React, { useState, useEffect } from "react";
import { X, RefreshCw, Zap, CheckCircle2, AlertTriangle, Database, Trash2 } from "lucide-react";
import { triggerRazorpaySync, seedDemoData, resetDemoData } from "@/lib/api";

interface DemoSyncModalProps {
  isOpen: boolean;
  batchId?: string;
  onClose: () => void;
  onSuccess: () => void;
}

export const DemoSyncModal: React.FC<DemoSyncModalProps> = ({
  isOpen,
  batchId = "default",
  onClose,
  onSuccess,
}) => {
  const [loadingSync, setLoadingSync] = useState(false);
  const [loadingSeed, setLoadingSeed] = useState(false);
  const [loadingReset, setLoadingReset] = useState(false);
  const [successMsg, setSuccessMsg] = useState<string | null>(null);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  useEffect(() => {
    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape" && isOpen) onClose();
    };
    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, [isOpen, onClose]);

  useEffect(() => {
    if (isOpen) {
      setSuccessMsg(null);
      setErrorMsg(null);
    }
  }, [isOpen, batchId]);

  if (!isOpen) return null;

  const handleSync = async () => {
    setLoadingSync(true);
    setSuccessMsg(null);
    setErrorMsg(null);
    try {
      const result = await triggerRazorpaySync(100, batchId);
      const synced = `Synced ${result?.fetched_count ?? 0} Razorpay settlement(s)`;
      setSuccessMsg(
        result?.reconciliation_triggered === false
          ? `${synced}. Reconciliation did not run for batch "${batchId}": it has no statement rows or the period is signed off.`
          : `${synced} for batch "${batchId}" and ran reconciliation.`
      );
      onSuccess();
    } catch (err: any) {
      setErrorMsg(err?.message || "Failed to sync Razorpay settlements. Check backend logs and API credentials.");
      if (err?.code === "BATCH_LOCKED") onSuccess(); // reload so the dashboard shows the locked period
    } finally {
      setLoadingSync(false);
    }
  };

  const handleSeed = async (count: number = 60) => {
    setLoadingSeed(true);
    setSuccessMsg(null);
    setErrorMsg(null);
    try {
      const data = await seedDemoData(count, batchId);
      setSuccessMsg(
        `Seeded ${data.total_bank_transactions} bank transactions & ${data.total_settlements} Razorpay settlements in "${batchId}". Reconciled ${data.reconciled_logs} rows.`
      );
      onSuccess();
    } catch (err: any) {
      setErrorMsg("Seeding failed: " + (err?.message || "Unknown error"));
      if (err?.code === "BATCH_LOCKED") onSuccess();
    } finally {
      setLoadingSeed(false);
    }
  };

  const handleReset = async () => {
    if (!window.confirm(`Are you sure you want to clear all transactions in "${batchId}" and reset the ledger?`)) return;
    setLoadingReset(true);
    setSuccessMsg(null);
    setErrorMsg(null);
    try {
      await resetDemoData(batchId);
      setSuccessMsg(`Ledger "${batchId}" cleared! The dashboard is now in a clean zero state.`);
      onSuccess();
    } catch (err: any) {
      setErrorMsg("Reset failed: " + (err?.message || "Unknown error"));
      if (err?.code === "BATCH_LOCKED") onSuccess();
    } finally {
      setLoadingReset(false);
    }
  };

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/75 backdrop-blur-xs p-3 sm:p-4">
      <div className="bg-[#0c0e12] border border-[#1e222d] rounded-xl max-w-lg w-full overflow-hidden shadow-2xl animate-in fade-in zoom-in-95 duration-150 max-h-[90vh] flex flex-col">
        {/* Header */}
        <div className="p-4 bg-[#111318] border-b border-[#1e222d] flex items-center justify-between shrink-0">
          <div className="flex items-center gap-3">
            <div className="p-2 bg-[#151820] border border-[#282e3d] rounded-md text-amber-400">
              <Zap className="w-4 h-4 shrink-0" />
            </div>
            <div>
              <h3 className="text-sm font-semibold text-neutral-100 font-sans flex items-center gap-2">
                Sync Gateway & Test Data
              </h3>
              <p className="text-[11px] text-neutral-400 font-mono">
                Razorpay REST Ingestion & 60-Row Test Fixtures
              </p>
            </div>
          </div>
          <button
            onClick={onClose}
            className="text-neutral-400 hover:text-neutral-200 p-1.5 rounded-md hover:bg-neutral-800 transition cursor-pointer"
          >
            <X className="w-4 h-4" />
          </button>
        </div>

        {/* Body */}
        <div className="p-4 space-y-3 text-xs font-sans overflow-y-auto touch-scroll flex-1">
          {/* Card 1: Seed 60 golden synthetic records */}
          <div className="fin-card rounded-lg p-3.5 space-y-2 shadow-xs">
            <div className="flex items-center justify-between">
              <span className="font-semibold text-neutral-100 flex items-center gap-2 text-xs">
                <Database className="w-4 h-4 text-neutral-400 shrink-0" />
                Seed 60 Golden Test Transactions
              </span>
              <span className="text-[9px] font-mono px-1.5 py-0.2 rounded bg-neutral-900 text-neutral-300 border border-neutral-800 shrink-0">
                Golden Set
              </span>
            </div>
            <p className="text-neutral-400 text-[11px] leading-relaxed font-sans">
              Populates realistic transactions covering Exact Matches, Substring Matches, Fuzzy Descriptors, MDR fees (2%) + GST (18%), Section 194-O TDS (1%), Batched Settlements, Customer Refunds, FX deltas, Reversals, and Multi-candidate Conflicts.
            </p>
            <button
              onClick={() => handleSeed(60)}
              disabled={loadingSeed}
              className="w-full py-2 bg-neutral-100 hover:bg-white disabled:opacity-50 text-neutral-900 font-semibold rounded-md shadow-xs transition flex items-center justify-center gap-2 text-xs cursor-pointer"
            >
              {loadingSeed ? (
                <>
                  <div className="w-3.5 h-3.5 border-2 border-neutral-900 border-t-transparent rounded-full animate-spin"></div>
                  <span>Generating & Reconciling...</span>
                </>
              ) : (
                <>
                  <Zap className="w-3.5 h-3.5 text-amber-500" />
                  <span>Seed 60 Golden Records</span>
                </>
              )}
            </button>
          </div>

          {/* Card 2: Trigger Razorpay API Sync */}
          <div className="fin-card rounded-lg p-3.5 space-y-2 shadow-xs">
            <div className="flex items-center justify-between">
              <span className="font-semibold text-neutral-100 flex items-center gap-2 text-xs">
                <RefreshCw className="w-4 h-4 text-emerald-400 shrink-0" />
                Pull Settlements via Razorpay REST API
              </span>
              <span className="text-[9px] font-mono px-1.5 py-0.2 rounded bg-neutral-900 text-emerald-400 border border-emerald-800/60 shrink-0">
                Gateway Sync
              </span>
            </div>
            <p className="text-neutral-400 text-[11px] leading-relaxed font-sans">
              Fetches latest settlements using cursor pagination with exponential backoff, and automatically triggers multi-tier matching against statement rows.
            </p>
            <button
              onClick={handleSync}
              disabled={loadingSync}
              className="w-full py-2 bg-emerald-950/60 hover:bg-emerald-900/80 border border-emerald-800/80 disabled:opacity-50 text-emerald-300 font-semibold rounded-md shadow-xs transition flex items-center justify-center gap-2 text-xs cursor-pointer"
            >
              {loadingSync ? (
                <>
                  <div className="w-3.5 h-3.5 border-2 border-emerald-400 border-t-transparent rounded-full animate-spin"></div>
                  <span>Pulling via REST API...</span>
                </>
              ) : (
                <>
                  <RefreshCw className="w-3.5 h-3.5" />
                  <span>Sync from Razorpay</span>
                </>
              )}
            </button>
          </div>

          {/* Card 3: Reset & Clear Ledger (Zero State) */}
          <div className="fin-card rounded-lg p-3.5 space-y-2 shadow-xs border border-rose-950/40">
            <div className="flex items-center justify-between">
              <span className="font-semibold text-neutral-100 flex items-center gap-2 text-xs">
                <Trash2 className="w-4 h-4 text-rose-400 shrink-0" />
                Reset & Clear Ledger (Zero State)
              </span>
              <span className="text-[9px] font-mono px-1.5 py-0.2 rounded bg-rose-950/60 text-rose-300 border border-rose-800/60 shrink-0">
                Clean Wipe
              </span>
            </div>
            <p className="text-neutral-400 text-[11px] leading-relaxed font-sans">
              Wipes all seeded bank transactions and settlements, returning the dashboard to a completely clean zero-state ledger.
            </p>
            <button
              onClick={handleReset}
              disabled={loadingReset}
              className="w-full py-2 bg-rose-950/30 hover:bg-rose-900/50 border border-rose-800/50 hover:border-rose-700/80 disabled:opacity-50 text-rose-300 hover:text-rose-200 font-medium rounded-md transition flex items-center justify-center gap-2 text-xs cursor-pointer"
            >
              {loadingReset ? (
                <>
                  <div className="w-3.5 h-3.5 border-2 border-rose-400 border-t-transparent rounded-full animate-spin"></div>
                  <span>Clearing Ledger...</span>
                </>
              ) : (
                <>
                  <Trash2 className="w-3.5 h-3.5 text-rose-400" />
                  <span>Clear All Transactions</span>
                </>
              )}
            </button>
          </div>

          {/* Success / Error Banner */}
          {successMsg && (
            <div className="p-3 bg-emerald-950/40 border border-emerald-800/70 rounded-lg text-emerald-300 flex items-start gap-2.5 text-xs animate-in fade-in">
              <CheckCircle2 className="w-4 h-4 text-emerald-400 shrink-0 mt-0.5" />
              <span className="leading-relaxed font-medium">{successMsg}</span>
            </div>
          )}
          {errorMsg && (
            <div role="alert" className="p-3 bg-rose-950/40 border border-rose-800/70 rounded-lg text-rose-300 flex items-start gap-2.5 text-xs animate-in fade-in">
              <AlertTriangle className="w-4 h-4 text-rose-400 shrink-0 mt-0.5" />
              <span className="leading-relaxed font-medium">{errorMsg}</span>
            </div>
          )}
        </div>

        {/* Footer */}
        <div className="p-4 bg-[#111318] border-t border-[#1e222d] flex justify-end text-xs font-sans shrink-0">
          <button
            onClick={onClose}
            className="w-full sm:w-auto px-4 py-2 bg-neutral-800 hover:bg-neutral-700 border border-neutral-700 text-neutral-200 rounded-md transition text-center cursor-pointer"
          >
            Close
          </button>
        </div>
      </div>
    </div>
  );
};
