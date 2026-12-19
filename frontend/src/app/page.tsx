"use client";

import React, { useState, useEffect, useCallback, useMemo, useRef } from "react";
import { Header } from "@/components/Header";
import { SummaryCards } from "@/components/SummaryCards";
import { FilterBar } from "@/components/FilterBar";
import { ReconciliationTable } from "@/components/ReconciliationTable";
import { UploadModal } from "@/components/UploadModal";
import { DemoSyncModal } from "@/components/DemoSyncModal";
import { ExportConfirmModal } from "@/components/ExportConfirmModal";
import { ConflictDrawer } from "@/components/ConflictDrawer";
import { ExceptionDrawer } from "@/components/ExceptionDrawer";
import { SettlementQaPanel } from "@/components/SettlementQaPanel";
import { TallyExportModal } from "@/components/TallyExportModal";
import { SignOffModal } from "@/components/SignOffModal";
import { CheckCircle2, RotateCcw, X, AlertTriangle } from "lucide-react";
import {
  ReconciliationRecordItem,
  ReconciliationStatus,
  WaterfallSegmentId,
  BankAccount,
} from "@/lib/types";
import {
  API_BASE,
  fetchStatus,
  collectRecordWindows,
  LedgerSort,
  RecordQuery,
  approveRecord,
  batchApprove,
  denyRecord,
  revertRecord,
  resolveConflict,
  fetchBankAccounts,
  createBankAccount,
} from "@/lib/api";

const BANK_BATCH_MAP: Record<string, string> = {
  ALL: "default",
  HDFC: "hdfc",
  ICICI: "icici",
  SBI: "sbi",
  AXIS: "axis",
};

import { useLedgerRecords } from "@/lib/useLedgerRecords";
import { accountQuery, isConsolidatedScope } from "@/lib/account-scope";

interface ToastAction {
  id: string;
  message: string;
  type: "approve" | "deny" | "info";
  recordId: string;
  previousRecord?: ReconciliationRecordItem;
}

export default function DashboardPage() {
  const [status, setStatus] = useState<ReconciliationStatus | null>(null);
  const [accounts, setAccounts] = useState<BankAccount[]>([]);
  const [activeTab, setActiveTabState] = useState("ALL");
  const [selectedDiagnostic, setSelectedDiagnosticState] = useState("ALL");
  const [waterfallStage, setWaterfallStageState] = useState<WaterfallSegmentId | null>(null);
  const [searchQuery, setSearchQueryState] = useState("");
  const [selectedBank, setSelectedBankState] = useState("ALL");
  const activeBatchId = selectedBank === "ALL" ? "all" : (BANK_BATCH_MAP[selectedBank] ?? "default");
  useEffect(() => { void fetchBankAccounts().then(setAccounts).catch(() => setAccounts([])); }, []);
  const handleCreateAccount = async (input: { name: string; bank_name: string; account_number_last4: string; ifsc?: string }) => {
    try {
      const account = await createBankAccount(input);
      setAccounts((current) => [...current, account]);
      setSelectedBankState(account.id);
      setActionError(null);
    } catch (error) {
      setActionError(error instanceof Error ? error.message : "Unable to create the bank account. Check the details and retry.");
      throw error;
    }
  };
  const ledgerView = useRef(0);
  const [batchApproveLoading, setBatchApproveLoading] = useState(false);
  const [toast, setToast] = useState<ToastAction | null>(null);

  // Modals & Drawers
  const [isUploadOpen, setIsUploadOpen] = useState(false);
  const [isSyncOpen, setIsSyncOpen] = useState(false);
  const [isExportOpen, setIsExportOpen] = useState(false);
  const [isQaOpen, setIsQaOpen] = useState(false);
  const [isTallyConfirmOpen, setIsTallyConfirmOpen] = useState(false);
  const [isSignOffOpen, setIsSignOffOpen] = useState(false);
  const [conflictTarget, setConflictTarget] = useState<ReconciliationRecordItem | null>(null);
  const [exceptionTarget, setExceptionTarget] = useState<ReconciliationRecordItem | null>(null);

  const [scrollRequest, setScrollRequest] = useState<{ id: string; nonce: number } | null>(null);
  const scrollNonce = useRef(0);
  const handleScrollConsumed = useCallback((nonce: number) => {
    setScrollRequest((current) => current?.nonce === nonce ? null : current);
  }, []);

  const [sort, setSort] = useState<LedgerSort>("date");
  const [direction, setDirection] = useState<"asc" | "desc">("desc");
  const [anchorId, setAnchorId] = useState<string>();
  const [fromDate, setFromDate] = useState<string | undefined>();
  const [toDate, setToDate] = useState<string | undefined>();
  // Picking a tab or diagnostic leaves the waterfall card filter, so the two never narrow each other unseen.
  const setActiveTab = (value: string) => {
    setAnchorId(undefined);
    setWaterfallStageState(null);
    setActiveTabState(value);
  };
  const setSelectedDiagnostic = (value: string) => {
    setAnchorId(undefined);
    setWaterfallStageState(null);
    setSelectedDiagnosticState(value);
  };
  // A waterfall card lists exactly the rows behind its figures, so it starts from all tabs and diagnostics.
  const setWaterfallStage = (stage: WaterfallSegmentId | null) => {
    setAnchorId(undefined);
    setActiveTabState("ALL");
    setSelectedDiagnosticState("ALL");
    setWaterfallStageState(stage);
  };
  const setSearchQuery = (value: string) => { setAnchorId(undefined); setSearchQueryState(value); };
  const setSelectedBank = (value: string) => {
    ledgerView.current += 1;
    setAnchorId(undefined);
    setToast(null);
    setStatus(null);
    setIsSignOffOpen(false);
    setSelectedBankState(value);
  };
  const handleDateRangeChange = (from?: string, to?: string) => {
    setAnchorId(undefined);
    setFromDate(from);
    setToDate(to);
  };
  const [actionError, setActionError] = useState<string | null>(null);
  const [conflictRecords, setConflictRecords] = useState<ReconciliationRecordItem[]>([]);
  const [conflictLoading, setConflictLoading] = useState(false);
  const conflictRequest = useRef(0);
  const exportTriggerRef = useRef<HTMLElement | null>(null);
  const query = useMemo<RecordQuery>(() => ({
    batchId: activeBatchId, accountId: selectedBank === "ALL" || BANK_BATCH_MAP[selectedBank] ? undefined : selectedBank, status: activeTab, search: searchQuery,
    diagnostic: selectedDiagnostic, sort, direction,
    fromDate, toDate, waterfallStage: waterfallStage ?? undefined,
  }), [activeBatchId, selectedBank, activeTab, searchQuery, selectedDiagnostic, sort, direction, fromDate, toDate, waterfallStage]);
  const ledger = useLedgerRecords(query, anchorId);
  const { records, loading, pager } = ledger;
  const setRecords = pager.setRecords;
  // Only the newest status request may write: a slow reply for another bank must not set this one's lock state.
  const statusRequest = useRef(0);
  const loadStatus = useCallback(async () => {
    const request = ++statusRequest.current;
    const view = ledgerView.current;
    const accountId = selectedBank === "ALL" || BANK_BATCH_MAP[selectedBank] ? undefined : selectedBank;
    const next = await fetchStatus(activeBatchId, accountId);
    if (request === statusRequest.current && view === ledgerView.current) setStatus(next);
  }, [activeBatchId, selectedBank]);
  // Month-end close: a signed-off batch is read-only (the API answers 423 to writes).
  const isLocked = Boolean(status?.is_locked);
  const writesDisabled = isLocked || isConsolidatedScope(selectedBank);
  const isBatchLockedError = (err: unknown) => (err as { code?: string } | null)?.code === "BATCH_LOCKED";
  const loadData = useCallback(async () => {
    setActionError(null);
    try {
      await Promise.all([loadStatus(), pager.reload()]);
      return true;
    } catch {
      setActionError("Unable to refresh dashboard status. Please retry.");
      return false;
    }
  }, [pager, loadStatus]);
  useEffect(() => { void loadStatus().catch(() => setActionError("Unable to load dashboard status.")); }, [loadStatus]);

  const openConflict = async (record: ReconciliationRecordItem) => {
    if (writesDisabled) return;
    const request = ++conflictRequest.current;
    setConflictLoading(true);
    setActionError(null);
    try {
      const candidates = record.rzp_settlement_db_id ? await collectRecordWindows({
        // Resolving displaces claimants across the batch, including dates hidden in the ledger.
        ...query, fromDate: undefined, toDate: undefined,
        status: "CONFLICT", search: "", diagnostic: "ALL", waterfallStage: undefined,
        settlementId: record.rzp_settlement_db_id,
      }) : [];
      if (request !== conflictRequest.current) return;
      const current = candidates.find(candidate => candidate.id === record.id);
      if (!current) {
        setConflictTarget(null);
        await loadData();
        setActionError("This conflict changed while loading. Refresh and choose an active conflict.");
        return;
      }
      setConflictRecords(candidates);
      setConflictTarget(current);
    } catch {
      if (request === conflictRequest.current) setActionError("Unable to load all conflict candidates. Please retry.");
    } finally {
      if (request === conflictRequest.current) setConflictLoading(false);
    }
  };

  // Toast Auto-Dismiss
  useEffect(() => {
    if (toast) {
      const timer = setTimeout(() => setToast(null), 5000);
      return () => clearTimeout(timer);
    }
  }, [toast]);

  // Global Keyboard Shortcuts
  useEffect(() => {
    const handleKeyDown = (e: KeyboardEvent) => {
      // Don't intercept when typing in inputs/textareas
      const target = e.target as HTMLElement;
      if (target.tagName === "INPUT" || target.tagName === "TEXTAREA" || target.tagName === "SELECT") {
        if (e.key === "Escape") {
          target.blur();
        }
        return;
      }

      if (e.key === "/") {
        e.preventDefault();
        const searchInput = document.getElementById("ledger-search-input");
        searchInput?.focus();
      } else if (e.key === "?") {
        e.preventDefault();
        setIsQaOpen((prev) => !prev);
      } else if (e.key === "1") {
        setActiveTab("ALL");
      } else if (e.key === "2") {
        setActiveTab("MATCHED");
      } else if (e.key === "3") {
        setActiveTab("SUGGESTED");
      } else if (e.key === "4") {
        setActiveTab("CONFLICT");
      } else if (e.key === "5") {
        setActiveTab("EXCEPTION");
      } else if (e.key === "6") {
        setActiveTab("PENDING_SETTLEMENT_DATA");
      }
    };

    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, []);

  // Handle single-click Approve with Optimistic UI & Undo Toast
  const handleApprove = async (recordId: string) => {
    if (writesDisabled) return;
    const view = ledgerView.current;
    const targetRecord = records.find((r) => r.id === recordId);
    if (!targetRecord) return;

    // Optimistic local update
    setRecords((prev) =>
      prev.map((r) =>
        r.id === recordId
          ? {
              ...r,
              match_status: "MATCHED",
              human_action: "APPROVED",
            }
          : r
      )
    );

    try {
      const updated = await approveRecord(recordId);
      if (view !== ledgerView.current) return;
      setRecords((prev) => prev.map((r) => (r.id === recordId ? updated : r)));
      setToast({
        id: `toast-${Date.now()}`,
        message: `Approved settlement match for ${targetRecord.bank_utr || "Record #" + targetRecord.id}`,
        type: "approve",
        recordId: updated.id,
        previousRecord: targetRecord,
      });
      await loadData();
    } catch (err) {
      if (view !== ledgerView.current) return;
      console.error("Approve failed:", err);
      // Revert on error
      setRecords((prev) => prev.map((r) => (r.id === recordId ? targetRecord : r)));
      if (isBatchLockedError(err)) void loadData();
      setToast({
        id: `toast-err-${Date.now()}`,
        message: isBatchLockedError(err)
          ? "This period was signed off. The ledger is read-only."
          : "Failed to save approval. Reverted changes.",
        type: "deny",
        recordId,
      });
    }
  };

  // Handle single-click Deny with Optimistic UI & Undo Toast
  const handleDeny = async (recordId: string) => {
    if (writesDisabled) return;
    const view = ledgerView.current;
    const targetRecord = records.find((r) => r.id === recordId);
    if (!targetRecord) return;

    // Optimistic local update
    setRecords((prev) =>
      prev.map((r) =>
        r.id === recordId
          ? {
              ...r,
              match_status: "EXCEPTION",
              human_action: "DENIED",
              diagnostic_type: "UNRESOLVED",
            }
          : r
      )
    );

    try {
      const updated = await denyRecord(recordId);
      if (view !== ledgerView.current) return;
      setRecords((prev) => prev.map((r) => (r.id === recordId ? updated : r)));
      setToast({
        id: `toast-${Date.now()}`,
        message: `Moved ${targetRecord.bank_utr || "Record #" + targetRecord.id} to Exceptions`,
        type: "deny",
        recordId: updated.id,
        previousRecord: targetRecord,
      });
      await loadData();
    } catch (err) {
      if (view !== ledgerView.current) return;
      console.error("Deny failed:", err);
      setRecords((prev) => prev.map((r) => (r.id === recordId ? targetRecord : r)));
      if (isBatchLockedError(err)) void loadData();
      setToast({
        id: `toast-err-${Date.now()}`,
        message: isBatchLockedError(err)
          ? "This period was signed off. The ledger is read-only."
          : "Failed to save denial. Reverted changes.",
        type: "deny",
        recordId,
      });
    }
  };

  // Handle Undo from Toast
  const handleUndo = async () => {
    if (isLocked || !toast?.previousRecord) return;
    const view = ledgerView.current;
    const { previousRecord, recordId } = toast;
    if (!recordId) return;
    setRecords((prev) => prev.map((r) => (r.id === recordId ? { ...previousRecord, id: recordId } : r)));
    setToast(null);
    try {
      const updated = await revertRecord(recordId);
      if (view !== ledgerView.current) return;
      setRecords((prev) => prev.map((r) => (r.id === recordId ? updated : r)));
      await loadData();
    } catch (err) {
      if (view !== ledgerView.current) return;
      console.error("Undo revert failed:", err);
      await loadData();
      if (view !== ledgerView.current) return;
      setToast({
        id: `toast-undo-err-${Date.now()}`,
        message: "Failed to undo previous action on server.",
        type: "deny",
        recordId,
      });
    }
  };

  // Handle Batch Approve High-Confidence (≥90%)
  const handleBatchApprove = async () => {
    if (writesDisabled) return;
    if (activeTab !== "ALL" && activeTab !== "SUGGESTED") return;
    setActionError(null);
    setBatchApproveLoading(true);
    try {
      const accountId = selectedBank === "ALL" || BANK_BATCH_MAP[selectedBank] ? undefined : selectedBank;
      const result = await batchApprove(activeBatchId, 0.9, accountId);
      const refreshed = await loadData();
      setToast({
        id: `toast-batch-${Date.now()}`,
        message: refreshed
          ? `Approved ${result.approved_count} high-confidence suggestion${result.approved_count === 1 ? "" : "s"}`
          : `Approved ${result.approved_count} suggestion${result.approved_count === 1 ? "" : "s"}, but the ledger did not refresh. Reload to see current results.`,
        type: "info",
        recordId: "batch",
      });
    } catch (err) {
      console.error("Batch approve failed:", err);
      const refreshed = await loadData();
      setToast({
        id: `toast-batch-error-${Date.now()}`,
        message: refreshed
          ? "Approval result could not be confirmed. Ledger refreshed; review current suggestions before retrying."
          : "Approval result could not be confirmed and the ledger could not refresh. Reload before retrying.",
        type: "deny",
        recordId: "batch",
      });
    } finally {
      setBatchApproveLoading(false);
    }
  };

  // Handle Conflict Resolve
  const handleResolveConflict = async (
    recordId: string,
    chosenSettlementId: string,
    note?: string
  ) => {
    // Throw, so the drawer shows the reason and stays open instead of closing as if it had resolved.
    if (writesDisabled) throw new Error("The consolidated view is read-only; select a concrete account to modify records.");
    try {
      await resolveConflict(recordId, chosenSettlementId, note);
      await loadData();
    } catch (err) {
      console.error("Resolve conflict failed:", err);
      if (isBatchLockedError(err)) void loadData();
      throw err;
    }
  };

  // Handle source record jump from Q&A
  const handleSelectRecordFromQa = (recordId: string) => {
    setIsQaOpen(false);
    setActiveTab("ALL"); // Reset filter so record is visible
    setSelectedDiagnostic("ALL");
    setSearchQuery("");
    setFromDate(undefined);
    setToDate(undefined);
    setSort("date");
    setDirection("desc");
    setAnchorId(recordId);
    // The table is virtualized, so the row may not be in the DOM; let it scroll by index.
    setScrollRequest({ id: recordId, nonce: ++scrollNonce.current });
  };

  const handleExportCsv = () => {
    const query = selectedBank === "ALL" || BANK_BATCH_MAP[selectedBank] ? "" : accountQuery(selectedBank);
    window.open(`${API_BASE}/reconciliation/${encodeURIComponent(activeBatchId)}/export${query}`, "_blank");
  };

  // The Excel button only opens the confirmation dialog; the download starts when it is confirmed.
  // The click event is remembered so the dialog can give focus back to the button on close.
  const handleExportXlsx = (event?: React.MouseEvent<HTMLElement>) => {
    exportTriggerRef.current = event?.currentTarget ?? null;
    setIsExportOpen(true);
  };

  const confirmExportXlsx = () => {
    const query = selectedBank === "ALL" || BANK_BATCH_MAP[selectedBank] ? "" : accountQuery(selectedBank);
    window.open(`${API_BASE}/reconciliation/${encodeURIComponent(activeBatchId)}/export-xlsx${query}`, "_blank");
  };

  const handleExportTally = () => setIsTallyConfirmOpen(true);

  const confirmExportTally = () => {
    setIsTallyConfirmOpen(false);
    const query = selectedBank === "ALL" || BANK_BATCH_MAP[selectedBank] ? "" : accountQuery(selectedBank);
    window.open(`${API_BASE}/reconciliation/${encodeURIComponent(activeBatchId)}/export-tally-xml${query}`, "_blank");
  };
  const cancelExportTally = useCallback(() => setIsTallyConfirmOpen(false), []);

  const isEmpty = Boolean(status && status.total_records === 0);
  return (
    <div className="min-h-screen bg-[#090a0f] text-neutral-100 flex flex-col font-sans selection:bg-neutral-800 selection:text-white">
      {/* Header Navigation */}
      <Header
        selectedBank={selectedBank}
        onBankChange={setSelectedBank}
        onOpenUpload={() => setIsUploadOpen(true)}
        onOpenSync={() => setIsSyncOpen(true)}
        onToggleQa={() => setIsQaOpen(!isQaOpen)}
        isQaOpen={isQaOpen}
        onExportTally={handleExportTally}
        onExportXlsx={handleExportXlsx}
        periodDate={status?.last_reconciled_at}
        onOpenSignOff={() => setIsSignOffOpen(true)}
        isLocked={writesDisabled}
        accounts={accounts}
        onCreateAccount={handleCreateAccount}
        lockedBy={status?.locked_by}
        lockedAt={status?.locked_at}
        lockNote={status?.lock_note}
      />

      <TallyExportModal
        isOpen={isTallyConfirmOpen}
        status={status}
        batchId={activeBatchId}
        onConfirm={confirmExportTally}
        onCancel={cancelExportTally}
      />

      {/* Main Financial Workspace */}
      <main className="flex-1 w-full max-w-[1920px] mx-auto px-3 sm:px-6 lg:px-8 py-4 sm:py-5 space-y-6">
        {(actionError || conflictLoading) && <div role={actionError ? "alert" : "status"} className="text-sm text-amber-300">
          {actionError || "Loading all conflict candidates..."}
          {actionError && <button onClick={loadData} className="ml-3 underline">Retry refresh</button>}
        </div>}
        {anchorId && <div className="text-xs text-neutral-300">Showing from cited record.
          <button onClick={() => setAnchorId(undefined)} className="ml-3 underline">Return to first records</button>
        </div>}
        <SummaryCards
          status={status}
          batchId={activeBatchId}
          activeStage={waterfallStage}
          onOpenUpload={() => setIsUploadOpen(true)}
          onOpenSync={() => setIsSyncOpen(true)}
          onFilterTab={(tab) => {
            setActiveTab(tab);
            setSelectedDiagnostic("ALL");
          }}
          onSelectStage={setWaterfallStage}
        />

        {!isEmpty && (
          <>
            <FilterBar
              activeTab={activeTab}
              onTabChange={(tab) => {
                setActiveTab(tab);
                setSelectedDiagnostic("ALL");
             }}
              searchQuery={searchQuery}
              onSearchChange={setSearchQuery}
              status={status}
              onExportCsv={handleExportCsv}
              selectedDiagnostic={selectedDiagnostic}
              onDiagnosticChange={setSelectedDiagnostic}
              onBatchApprove={handleBatchApprove}
              batchApproveLoading={batchApproveLoading}
              fromDate={fromDate}
              toDate={toDate}
              onDateRangeChange={handleDateRangeChange}
              periodDate={status?.last_reconciled_at}
              isLocked={writesDisabled}
            />

             <ReconciliationTable
                key={ledger.revision}
                records={records}
                totalCount={ledger.totalCount}
                hasMore={ledger.hasMore}
                loadingMore={loading && records.length > 0}
                error={ledger.error}
                onLoadMore={pager.loadMore}
                onRetry={pager.retry}
                serverSort={{ field: sort, order: direction }}
                onSortChange={(field, order) => { setSort(field); setDirection(order); setAnchorId(undefined); }}
                scrollRequest={scrollRequest}
                onScrollConsumed={handleScrollConsumed}
                onApprove={handleApprove}
                onDeny={handleDeny}
                onOpenConflict={openConflict}
                onOpenException={(r) => setExceptionTarget(r)}
                isLocked={writesDisabled}
                loading={loading}
              />
            </>
         )}
      </main>
      {/* Slide-out Settlement Q&A Copilot Panel */}
      <SettlementQaPanel
        isOpen={isQaOpen}
        batchId={activeBatchId}
        onClose={() => setIsQaOpen(false)}
        onSelectRecord={handleSelectRecordFromQa}
      />

      {/* Bank Statement Upload Modal */}
      <UploadModal
        isOpen={isUploadOpen}
        batchId={activeBatchId === "all" ? "default" : activeBatchId}
        bankAccountId={selectedBank === "ALL" || BANK_BATCH_MAP[selectedBank] ? undefined : selectedBank}
        onClose={() => setIsUploadOpen(false)}
        onUploadSuccess={loadData}
      />

      {/* Month-end Close & Sign Off */}
      <SignOffModal
        isOpen={isSignOffOpen}
        onClose={() => setIsSignOffOpen(false)}
        batchId={activeBatchId}
        periodDate={status?.last_reconciled_at}
        onLocked={loadData}
      />

      {/* Demo Sync / Synthetic Seeder Modal */}
      <DemoSyncModal
        isOpen={isSyncOpen}
        batchId={activeBatchId}
        onClose={() => setIsSyncOpen(false)}
        onSuccess={loadData}
      />

      {/* Export Excel confirmation: shows what the workbook holds before it downloads */}
      <ExportConfirmModal
        isOpen={isExportOpen}
        onClose={() => setIsExportOpen(false)}
        onConfirm={confirmExportXlsx}
        batchId={activeBatchId}
        status={status}
        returnFocusRef={exportTriggerRef}
      />

      {/* Conflict Resolution Drawer */}
      <ConflictDrawer
        record={conflictTarget}
        allRecords={conflictRecords}
        onClose={() => setConflictTarget(null)}
        onResolve={handleResolveConflict}
      />

      {/* Exception Audit Inspector Drawer */}
      <ExceptionDrawer
        record={exceptionTarget}
        onClose={() => setExceptionTarget(null)}
      />

      {/* Optimistic Action Undo Toast Snackbar */}
      {toast && (
        <div className="fixed bottom-5 left-5 sm:left-6 z-50 flex items-center gap-3.5 bg-[#151820] border border-[#282e3d] shadow-2xl rounded-lg px-4 py-3 text-xs text-neutral-200 animate-in fade-in slide-in-from-bottom-3 duration-200">
          <div className="flex items-center gap-2.5">
            {toast.type === "approve" || toast.type === "info" ? (
              <CheckCircle2 className="w-4 h-4 text-emerald-400 shrink-0" />
            ) : (
              <AlertTriangle className="w-4 h-4 text-rose-400 shrink-0" />
            )}
            <span className="font-medium text-neutral-200">{toast.message}</span>
          </div>
          <div className="flex items-center gap-2 pl-3 border-l border-[#282e3d]">
            {toast.previousRecord && (
              <button
                onClick={handleUndo}
                className="px-2.5 py-1 bg-neutral-800 hover:bg-neutral-700 text-neutral-200 rounded text-[11px] font-mono flex items-center gap-1.5 transition font-semibold cursor-pointer"
              >
                <RotateCcw className="w-3 h-3" />
                <span>Undo</span>
              </button>
            )}
            <button
              onClick={() => setToast(null)}
              className="p-1 text-neutral-400 hover:text-neutral-200 rounded transition cursor-pointer"
            >
              <X className="w-3.5 h-3.5" />
            </button>
          </div>
        </div>
      )}
    </div>
  );
}
