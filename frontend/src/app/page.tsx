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
} from "@/lib/api";

const BANK_BATCH_MAP: Record<string, string> = {
  ALL: "default",
  HDFC: "hdfc",
  ICICI: "icici",
  SBI: "sbi",
  AXIS: "axis",
};

import { useLedgerRecords } from "@/lib/useLedgerRecords";
import {
  canReview,
  isTypingTarget,
  ledgerShortcut,
  focusAnnouncement,
  moveFocus,
  refocusAfterChange,
} from "@/lib/ledgerShortcuts";

interface ToastAction {
  id: string;
  message: string;
  type: "approve" | "deny" | "info";
  recordId: string;
  previousRecord?: ReconciliationRecordItem;
}

export default function DashboardPage() {
  const [status, setStatus] = useState<ReconciliationStatus | null>(null);
  const [activeTab, setActiveTabState] = useState("ALL");
  const [selectedDiagnostic, setSelectedDiagnosticState] = useState("ALL");
  const [waterfallStage, setWaterfallStageState] = useState<WaterfallSegmentId | null>(null);
  const [searchQuery, setSearchQueryState] = useState("");
  const [selectedBank, setSelectedBankState] = useState("ALL");
  const activeBatchId = BANK_BATCH_MAP[selectedBank] ?? "default";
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
  // Row picked with J/K for keyboard review (A approves, D denies).
  const [focusedRecordId, setFocusedRecordId] = useState<string | null>(null);
  const focusedIndex = useRef(-1);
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
    batchId: activeBatchId, status: activeTab, search: searchQuery,
    diagnostic: selectedDiagnostic, sort, direction,
    fromDate, toDate, waterfallStage: waterfallStage ?? undefined,
  }), [activeBatchId, activeTab, searchQuery, selectedDiagnostic, sort, direction, fromDate, toDate, waterfallStage]);
  const ledger = useLedgerRecords(query, anchorId);
  const { records, loading, pager } = ledger;
  const setRecords = pager.setRecords;
  // Only the newest status request may write: a slow reply for another bank must not set this one's lock state.
  const statusRequest = useRef(0);
  const loadStatus = useCallback(async () => {
    const request = ++statusRequest.current;
    const view = ledgerView.current;
    const next = await fetchStatus(activeBatchId);
    if (request === statusRequest.current && view === ledgerView.current) setStatus(next);
  }, [activeBatchId]);
  // Month-end close: a signed-off batch is read-only (the API answers 423 to writes).
  const isLocked = Boolean(status?.is_locked);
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

  // A new tab, search, bank or date range starts keyboard review from the top again.
  useEffect(() => {
    setFocusedRecordId(null);
    focusedIndex.current = -1;
  }, [query]);

  // Approving from the Suggested tab reloads the ledger without that row, so
  // focus moves to the row that took its place instead of getting lost.
  useEffect(() => {
    const next = refocusAfterChange(records.map((r) => r.id), focusedRecordId, focusedIndex.current);
    focusedIndex.current = next.index;
    if (next.focusedId !== focusedRecordId) setFocusedRecordId(next.focusedId);
  }, [records, focusedRecordId]);

  const openConflict = async (record: ReconciliationRecordItem) => {
    if (isLocked) return;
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

  // The listener is registered once, so it reads the current rows, overlays
  // and handlers through this ref instead of a stale closure.
  const shortcutState = useRef<{
    records: ReconciliationRecordItem[];
    focusedRecordId: string | null;
    overlayOpen: boolean;
    approve: (recordId: string) => void;
    deny: (recordId: string) => void;
  }>({ records: [], focusedRecordId: null, overlayOpen: false, approve: () => {}, deny: () => {} });

  // Global Keyboard Shortcuts
  useEffect(() => {
    const handleKeyDown = (e: KeyboardEvent) => {
      // Don't intercept when typing in inputs/textareas
      const target = e.target as HTMLElement;
      if (isTypingTarget(target)) {
        if (e.key === "Escape") {
          target.blur();
        }
        return;
      }

      const state = shortcutState.current;
      const shortcut = ledgerShortcut(e, {
        // Header owns the shortcuts modal and the gateway drawer; both render as dialogs.
        overlayOpen: state.overlayOpen || document.querySelector('[role="dialog"]') !== null,
        rowFocused: state.focusedRecordId !== null,
      });
      if (!shortcut) return;

      switch (shortcut.type) {
        case "search":
          e.preventDefault();
          document.getElementById("ledger-search-input")?.focus();
          break;
        case "assistant":
          e.preventDefault();
          setIsQaOpen((prev) => !prev);
          break;
        case "tab":
          setActiveTab(shortcut.tab);
          break;
        case "move": {
          const next = moveFocus(state.records.map((r) => r.id), state.focusedRecordId, shortcut.delta);
          if (next === null) return;
          e.preventDefault();
          setFocusedRecordId(next);
          break;
        }
        case "clearFocus":
          setFocusedRecordId(null);
          break;
        case "approve":
        case "deny": {
          const record = state.records.find((r) => r.id === state.focusedRecordId);
          // Matched, conflict and exception rows have no approve/deny step: no-op.
          if (!record || !canReview(record)) return;
          e.preventDefault();
          if (shortcut.type === "approve") state.approve(record.id);
          else state.deny(record.id);
          break;
        }
      }
    };

    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, []);

  // Handle single-click Approve with Optimistic UI & Undo Toast
  const handleApprove = async (recordId: string) => {
    if (isLocked) return;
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
    if (isLocked) return;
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

  useEffect(() => {
    shortcutState.current = {
      records,
      focusedRecordId,
      overlayOpen: Boolean(
        isUploadOpen || isSyncOpen || isExportOpen || isTallyConfirmOpen || conflictTarget || exceptionTarget
      ),
      approve: (id) => void handleApprove(id),
      deny: (id) => void handleDeny(id),
    };
  });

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
    if (isLocked) return;
    if (activeTab !== "ALL" && activeTab !== "SUGGESTED") return;
    setActionError(null);
    setBatchApproveLoading(true);
    try {
      const result = await batchApprove(activeBatchId, 0.9);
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
    if (isLocked) throw new Error("This period was signed off. The ledger is read-only.");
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
    window.open(`${API_BASE}/reconciliation/${encodeURIComponent(activeBatchId)}/export`, "_blank");
  };

  // The Excel button only opens the confirmation dialog; the download starts when it is confirmed.
  // The click event is remembered so the dialog can give focus back to the button on close.
  const handleExportXlsx = (event?: React.MouseEvent<HTMLElement>) => {
    exportTriggerRef.current = event?.currentTarget ?? null;
    setIsExportOpen(true);
  };

  const confirmExportXlsx = () => {
    window.open(`${API_BASE}/reconciliation/${encodeURIComponent(activeBatchId)}/export-xlsx`, "_blank");
  };

  const handleExportTally = () => setIsTallyConfirmOpen(true);

  const confirmExportTally = () => {
    setIsTallyConfirmOpen(false);
    window.open(`${API_BASE}/reconciliation/${encodeURIComponent(activeBatchId)}/export-tally-xml`, "_blank");
  };
  const cancelExportTally = useCallback(() => setIsTallyConfirmOpen(false), []);

  const isEmpty = Boolean(status && status.total_records === 0);
  const focusedPosition = focusedRecordId === null ? -1 : records.findIndex((r) => r.id === focusedRecordId);
  const focusedLabel =
    focusedPosition < 0 ? "" : focusAnnouncement(records[focusedPosition], focusedPosition + 1, records.length);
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
        isLocked={isLocked}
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
              isLocked={isLocked}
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
                focusedRecordId={focusedRecordId}
                scrollRequest={scrollRequest}
                onScrollConsumed={handleScrollConsumed}
                onApprove={handleApprove}
                onDeny={handleDeny}
                onOpenConflict={openConflict}
                onOpenException={(r) => setExceptionTarget(r)}
                isLocked={isLocked}
                loading={loading}
              />
            </>
         )}
      </main>
      {/* Screen readers hear which row A / D will act on as J / K move it */}
      <div aria-live="polite" aria-atomic="true" className="sr-only" data-testid="ledger-focus-announcer">
        {focusedLabel}
      </div>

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
        batchId={activeBatchId}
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
