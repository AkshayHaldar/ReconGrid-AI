import React, { useState, useMemo, useRef, useEffect, useCallback } from "react";
import { observedBlockSize } from "@/lib/rowMeasure";
import { revealDelta } from "@/lib/ledgerShortcuts";
import { useVirtualizer, Virtualizer } from "@tanstack/react-virtual";
import {
  Check,
  X,
  Copy,
  CheckCheck,
  Split,
  Eye,
  ArrowDownRight,
  ArrowUpRight,
  ShieldAlert,
  ChevronDown,
  ChevronUp,
  ArrowUpDown,
  FileText,
  Code2,
  Percent,
  Layers,
  Lock,
} from "lucide-react";
import { ReconciliationRecordItem } from "@/lib/types";
import { formatDate, formatINR } from "@/lib/formatters";
import { StatusBadge } from "./StatusBadge";
import { AdjustmentList } from "./AdjustmentList";
import { LedgerSort } from "@/lib/api";

interface ReconciliationTableProps {
  records: ReconciliationRecordItem[];
  /** Row picked with J/K on the dashboard; it is outlined and kept in view. */
  focusedRecordId?: string | null;
  /** Ask the table to scroll a record into view; bump `nonce` to repeat a jump. */
  scrollRequest?: { id: string; nonce: number } | null;
  onScrollConsumed?: (nonce: number) => void;
  onApprove: (recordId: string) => void;
  onDeny: (recordId: string) => void;
  onOpenConflict: (record: ReconciliationRecordItem) => void;
  onOpenException: (record: ReconciliationRecordItem) => void;
  /** The period is signed off: approve / deny / resolve are disabled and show a padlock. */
  isLocked?: boolean;
  loading: boolean;
  totalCount?: number | null;
  hasMore?: boolean;
  loadingMore?: boolean;
  error?: string | null;
  onLoadMore?: () => void;
  onRetry?: () => void;
  serverSort?: { field: LedgerSort; order: "asc" | "desc" };
  onSortChange?: (field: LedgerSort, order: "asc" | "desc") => void;
}

type SortField = "date" | "bank_amount" | "rzp_amount" | "delta_amount" | "bank_utr";
type SortOrder = "asc" | "desc";

// Estimated height of a collapsed row; real heights are measured after render.
const ROW_HEIGHT = 53;
// An empty <tr> with only a height collapses to 0 in WebKit; the spacer needs a real cell spanning every column.
const SPACER_COLSPAN = 9;

// Gap kept between a keyboard-focused row and the edge it is scrolled to.
const REVEAL_GAP = 8;
// Attempts (50 ms apart) to align a row the virtualizer has not mounted yet.
const REVEAL_TRIES = 10;
// Second alignment pass once layout above the ledger has settled.
const REVEAL_SETTLE_MS = 300;

/**
 * Scrolls a row fully into view below both sticky headers: the ledger's own
 * <thead> inside the scroll box, and the app header on the page. Their heights
 * change with the viewport width, so they are measured, not hard coded.
 */
function revealRow(row: HTMLElement, scrollBox: HTMLElement) {
  const box = scrollBox.getBoundingClientRect();
  const headHeight = scrollBox.querySelector("thead")?.getBoundingClientRect().height ?? 0;
  let rect = row.getBoundingClientRect();
  scrollBox.scrollTop += revealDelta(rect.top, rect.bottom, box.top + headHeight, box.bottom);

  const appHeader = document.querySelector("header");
  const pinned = appHeader && ["sticky", "fixed"].includes(getComputedStyle(appHeader).position);
  const pageTop = pinned ? appHeader.getBoundingClientRect().bottom : 0;
  rect = row.getBoundingClientRect();
  window.scrollBy(0, revealDelta(rect.top, rect.bottom, pageTop + REVEAL_GAP, window.innerHeight - REVEAL_GAP));
}

// Skip the synchronous getBoundingClientRect() the default measurer does when a
// row mounts (it forces a table layout per row while scrolling). The
// ResizeObserver entry arrives right after mount with the real size, so until
// then keep the last known one.
const measureRow = (
  el: Element,
  entry: ResizeObserverEntry | undefined,
  instance: Virtualizer<HTMLDivElement, Element>
) => {
  const measured = observedBlockSize(entry);
  if (measured !== undefined) return measured;
  const index = Number((el as HTMLElement).dataset.index);
  return instance.measurementsCache[index]?.size ?? ROW_HEIGHT;
};

const LOCKED_TITLE = "Period is locked and signed off (read-only)";

interface LedgerRowProps {
  r: ReconciliationRecordItem;
  index: number;
  isHighlighted: boolean;
  isFocused: boolean;
  highlightNonce?: number;
  onRowMount: (id: string, node: HTMLTableRowElement | null) => void;
  isExpanded: boolean;
  copiedKey: string | null;
  measureRef: (node: Element | null) => void;
  onToggle: (id: string) => void;
  onCopy: (text: string, id: string, e?: React.MouseEvent) => void;
  onApprove: (recordId: string) => void;
  onDeny: (recordId: string) => void;
  onOpenConflict: (record: ReconciliationRecordItem) => void;
  onOpenException: (record: ReconciliationRecordItem) => void;
  isLocked: boolean;
}

// Memoized so a scroll tick (which re-renders the table) only touches rows
// that actually mounted or changed.
const LedgerRow = React.memo(function LedgerRow({
  r,
  index,
  isHighlighted,
  isFocused,
  highlightNonce,
  onRowMount,
  isExpanded,
  copiedKey,
  measureRef,
  onToggle,
  onCopy,
  onApprove,
  onDeny,
  onOpenConflict,
  onOpenException,
  isLocked,
}: LedgerRowProps) {
  const isDebit = r.bank_direction === "DEBIT";
  const deltaNum = parseFloat(r.delta_amount || "0");
  const hasNonZeroDelta = deltaNum > 0;
  const rowRef = useCallback((node: HTMLTableRowElement | null) => onRowMount(r.id, node), [onRowMount, r.id]);

  return (
        <tbody
          data-index={index}
          ref={measureRef}
          className="font-sans"
        >
          <tr
            key={highlightNonce}
            ref={rowRef}
            id={`record-${r.id}`}
            aria-rowindex={index + 2}
            aria-current={isFocused ? "true" : undefined}
            onClick={() => onToggle(r.id)}
            className={`border-b border-[#161922] hover:bg-[#141720] cursor-pointer transition-colors duration-100 ${
              index % 2 === 0 ? "table-row-even" : "table-row-odd"
            } ${isHighlighted ? "citation-highlight" : ""} ${isFocused ? "ledger-row-focused" : ""} ${
              isDebit ? "bg-rose-950/20 hover:bg-rose-950/30" : ""
            }`}
          >
            {/* Expand/Collapse Chevron */}
            <td className="py-2.5 px-2 text-center text-neutral-500 hover:text-neutral-300">
              {isExpanded ? (
                <ChevronUp className="w-3.5 h-3.5 mx-auto text-neutral-300" />
              ) : (
                <ChevronDown className="w-3.5 h-3.5 mx-auto" />
              )}
            </td>

            {/* Date */}
            <td className="py-2.5 px-3 text-neutral-300 font-mono whitespace-nowrap text-[11px] font-tabular">
              {formatDate(r.date)}
            </td>

            {/* Bank UTR & Narrative */}
            <td className="py-2.5 px-3">
              <div className="flex flex-col">
                {r.bank_utr ? (
                  <div className="flex items-center gap-1.5">
                    <span className="font-mono font-semibold text-neutral-100 text-xs tracking-tight">
                      {r.bank_utr}
                    </span>
                    <button
                      onClick={(e) => onCopy(r.bank_utr || "", `utr-${r.id}`, e)}
                      className="text-neutral-500 hover:text-neutral-300 transition p-0.5 cursor-pointer"
                      title="Copy UTR"
                    >
                      {copiedKey === `utr-${r.id}` ? (
                        <CheckCheck className="w-3 h-3 text-emerald-400" />
                      ) : (
                        <Copy className="w-3 h-3" />
                      )}
                    </button>
                  </div>
                ) : (
                  <span className="text-neutral-500 text-[10px] font-mono italic">No UTR Detected</span>
                )}
                <span
                  className="text-neutral-400 text-[11px] truncate max-w-[220px] sm:max-w-sm md:max-w-lg lg:max-w-2xl xl:max-w-4xl"
                  title={r.bank_description}
                >
                  {r.bank_description}
                </span>
              </div>
            </td>

            {/* Bank Amount */}
            <td className="py-2.5 px-3 text-right font-mono whitespace-nowrap font-tabular">
              {isDebit ? (
                <div className="text-rose-400 flex items-center justify-end gap-1.5">
                  <span className="text-[9px] font-bold bg-rose-950/80 px-1.5 py-0.2 rounded border border-rose-800">
                    DR
                  </span>
                  <span className="font-semibold text-xs">({formatINR(r.bank_amount)})</span>
                </div>
              ) : (
                <div className="text-neutral-100 flex items-center justify-end gap-1.5">
                  <span className="text-[9px] font-bold bg-emerald-950/80 text-emerald-300 px-1.5 py-0.2 rounded border border-emerald-800/80">
                    CR
                  </span>
                  <span className="font-semibold text-xs">{formatINR(r.bank_amount)}</span>
                </div>
              )}
            </td>

            {/* RZP Settlement ID */}
            <td className="py-2.5 px-3 whitespace-nowrap">
              {r.rzp_settlement_id ? (
                <div className="flex items-center gap-1.5 font-mono text-xs text-sky-400">
                  <span className="truncate max-w-[130px] sm:max-w-[160px] lg:max-w-none" title={r.rzp_settlement_id}>
                    {r.rzp_settlement_id}
                  </span>
                  <button
                    onClick={(e) => onCopy(r.rzp_settlement_id || "", `setl-${r.id}`, e)}
                    className="text-neutral-500 hover:text-neutral-300 transition p-0.5 cursor-pointer"
                    title="Copy Settlement ID"
                  >
                    {copiedKey === `setl-${r.id}` ? (
                      <CheckCheck className="w-3 h-3 text-emerald-400" />
                    ) : (
                      <Copy className="w-3 h-3" />
                    )}
                  </button>
                </div>
              ) : (
                <span className="text-neutral-600 text-xs font-mono">--</span>
              )}
            </td>

            {/* RZP Net & Gross Split */}
            <td className="py-2.5 px-3 text-right font-mono whitespace-nowrap text-xs font-tabular">
              {r.rzp_amount ? (
                <div>
                  <div className="font-semibold text-neutral-100">{formatINR(r.rzp_amount)}</div>
                  {r.rzp_gross_amount && r.rzp_gross_amount !== r.rzp_amount && (
                    <div className="text-[10px] text-neutral-400 font-mono">
                      Gross {formatINR(r.rzp_gross_amount)}
                    </div>
                  )}
                </div>
              ) : (
                <span className="text-neutral-600">--</span>
              )}
            </td>

            {/* Delta / Discrepancy Amount */}
            <td className="py-2.5 px-3 text-right font-mono whitespace-nowrap text-xs font-tabular">
              {hasNonZeroDelta ? (
                <span
                  className={
                    r.match_status === "MATCHED" && r.diagnostic_type === "FEE_DEDUCTION"
                      ? "text-amber-400 font-semibold"
                      : r.match_status === "MATCHED" && r.diagnostic_type === "TDS_194O_DEDUCTION"
                      ? "text-yellow-400 font-semibold"
                      : "text-rose-400 font-semibold"
                  }
                >
                  {formatINR(r.delta_amount)}
                </span>
              ) : (
                <span className="text-emerald-500/70 text-[10px]">₹ 0.00</span>
              )}
            </td>

            {/* Status & Diagnostic Badge */}
            <td className="py-2.5 px-3 text-center whitespace-nowrap">
              <StatusBadge
                status={r.match_status}
                tier={r.match_tier}
                diagnosticType={r.diagnostic_type}
                confidence={r.confidence_score}
                note={r.diagnostic_note}
                onClick={() => {
                  if (r.match_status === "CONFLICT") onOpenConflict(r);
                  if (r.match_status === "EXCEPTION") onOpenException(r);
                }}
              />
            </td>

            {/* Actions */}
            <td className="py-2.5 px-3 text-right whitespace-nowrap">
              {r.match_status === "SUGGESTED" && (
                <div className="inline-flex items-center gap-1.5" onClick={(e) => e.stopPropagation()}>
                  <button
                    onClick={() => onApprove(r.id)}
                    disabled={isLocked}
                    className="p-1.5 bg-emerald-950/80 hover:bg-emerald-900 border border-emerald-800/80 text-emerald-300 rounded-md transition shadow-xs cursor-pointer disabled:opacity-40 disabled:cursor-not-allowed disabled:hover:bg-emerald-950/80"
                    title={isLocked ? LOCKED_TITLE : "Approve Settlement Match"}
                    aria-label={isLocked ? LOCKED_TITLE : "Approve Settlement Match"}
                  >
                    {isLocked ? <Lock className="w-3.5 h-3.5" /> : <Check className="w-3.5 h-3.5" />}
                  </button>
                  <button
                    onClick={() => onDeny(r.id)}
                    disabled={isLocked}
                    className="p-1.5 bg-rose-950/80 hover:bg-rose-900 border border-rose-800/80 text-rose-300 rounded-md transition shadow-xs cursor-pointer disabled:opacity-40 disabled:cursor-not-allowed disabled:hover:bg-rose-950/80"
                    title={isLocked ? LOCKED_TITLE : "Deny / Mark Exception"}
                    aria-label={isLocked ? LOCKED_TITLE : "Deny / Mark Exception"}
                  >
                    {isLocked ? <Lock className="w-3.5 h-3.5" /> : <X className="w-3.5 h-3.5" />}
                  </button>
                </div>
              )}

              {r.match_status === "CONFLICT" && (
                <button
                  onClick={(e) => {
                    e.stopPropagation();
                    onOpenConflict(r);
                  }}
                  disabled={isLocked}
                  title={isLocked ? LOCKED_TITLE : undefined}
                  className="px-2.5 py-1 bg-amber-950/80 hover:bg-amber-900 border border-amber-800/80 text-amber-300 rounded-md text-[10px] font-mono transition flex items-center gap-1 ml-auto shadow-xs cursor-pointer disabled:opacity-40 disabled:cursor-not-allowed disabled:hover:bg-amber-950/80"
                >
                  {isLocked ? <Lock className="w-3 h-3" /> : <Split className="w-3 h-3" />}
                  Resolve
                </button>
              )}

              {r.match_status === "EXCEPTION" && (
                <button
                  onClick={(e) => {
                    e.stopPropagation();
                    onOpenException(r);
                  }}
                  className="px-2.5 py-1 bg-[#151820] hover:bg-[#1d212c] border border-[#282e3d] text-neutral-300 rounded-md text-[10px] font-mono transition flex items-center gap-1 ml-auto shadow-xs cursor-pointer"
                >
                  <Eye className="w-3 h-3" />
                  Audit
                </button>
              )}

              {r.match_status === "MATCHED" && (
                <span className="text-[10px] font-mono text-emerald-400 font-semibold uppercase tracking-tight">
                  {r.human_action ? `CA ${r.human_action}` : "AUTO OK"}
                </span>
              )}
            </td>
          </tr>

          {/* Expandable Inline Detail View */}
          {isExpanded && (
            <tr aria-rowindex={index + 2} className="bg-[#0c0e12] border-y border-[#1e222d]">
              <td colSpan={9} className="p-4">
                <div className="grid grid-cols-1 md:grid-cols-3 gap-3 text-xs font-sans">
                  {/* Col 1: Mathematical Breakdown */}
                  <div className="bg-[#111318] border border-[#1e222d] rounded-lg p-3 space-y-2 font-mono">
                    <div className="flex items-center justify-between text-[10px] uppercase font-semibold text-neutral-300">
                      <span>Fee & Tax Decomposition</span>
                      <span className="text-neutral-500">Tier: {r.match_tier}</span>
                    </div>
                    <div className="space-y-1 text-neutral-300 text-[11px] font-tabular">
                      <div className="flex justify-between">
                        <span className="text-neutral-400">Gross Settlement:</span>
                        <span>{formatINR(r.rzp_gross_amount || r.rzp_amount)}</span>
                      </div>
                      <div className="flex justify-between text-amber-400">
                        <span>MDR Fee (2%):</span>
                        <span>-{formatINR(r.rzp_fees || "0")}</span>
                      </div>
                      <div className="flex justify-between text-yellow-400">
                        <span>GST on Fee (18%):</span>
                        <span>-{formatINR(r.rzp_tax || "0")}</span>
                      </div>
                      <div className="pt-1 border-t border-[#1e222d] flex justify-between font-bold text-emerald-400">
                        <span>Net Bank Payout:</span>
                        <span>{formatINR(r.rzp_amount || r.bank_amount)}</span>
                      </div>
                    </div>
                  </div>

                  {/* Col 2: Diagnostic & Reasoning */}
                  <div className="bg-[#111318] border border-[#1e222d] rounded-lg p-3 space-y-1.5">
                    <div className="text-[10px] uppercase font-semibold text-neutral-400 font-mono flex items-center justify-between">
                      <span>Deterministic Audit Reason</span>
                      <span className="text-emerald-400">Confidence: {Math.round((r.confidence_score || 1) * 100)}%</span>
                    </div>
                    <p className="text-neutral-200 text-xs leading-relaxed font-sans">
                      {r.diagnostic_note || "Deterministic match against gateway ledger without variance."}
                    </p>
                    <AdjustmentList items={r.rzp_adjustments} />
                    <div className="text-[10px] text-neutral-500 font-mono pt-1">
                      Matched at: {r.matched_at ? new Date(r.matched_at).toLocaleString() : "Real-time"}
                    </div>
                  </div>

                  {/* Col 3: Forensic Details & Actions */}
                  <div className="bg-[#111318] border border-[#1e222d] rounded-lg p-3 flex flex-col justify-between space-y-2 font-mono">
                    <div>
                      <div className="text-[10px] uppercase font-semibold text-neutral-400 mb-1">
                        Bank Statement Data
                      </div>
                      <div className="text-[11px] text-neutral-300 truncate">
                        <strong>Desc:</strong> {r.bank_description}
                      </div>
                      <div className="text-[11px] text-neutral-300">
                        <strong>Direction:</strong> {r.bank_direction}
                      </div>
                    </div>
                    <div className="flex justify-end gap-2 pt-1">
                      {r.match_status === "CONFLICT" && (
                        <button
                          onClick={(e) => {
                            e.stopPropagation();
                            onOpenConflict(r);
                          }}
                          disabled={isLocked}
                          title={isLocked ? LOCKED_TITLE : undefined}
                          className="px-3 py-1 bg-amber-600 hover:bg-amber-500 text-white rounded text-xs font-sans font-semibold transition cursor-pointer disabled:opacity-40 disabled:cursor-not-allowed"
                        >
                          Open Conflict Resolver
                        </button>
                      )}
                      {r.match_status === "EXCEPTION" && (
                        <button
                          onClick={(e) => {
                            e.stopPropagation();
                            onOpenException(r);
                          }}
                          className="px-3 py-1 bg-neutral-100 hover:bg-white text-neutral-900 rounded text-xs font-sans font-semibold transition cursor-pointer"
                        >
                          Forensic Exception View
                        </button>
                      )}
                    </div>
                  </div>
                </div>
              </td>
            </tr>
          )}
        </tbody>
  );
});

export const ReconciliationTable: React.FC<ReconciliationTableProps> = ({
  records,
  focusedRecordId = null,
  scrollRequest,
  onScrollConsumed,
  onApprove,
  onDeny,
  onOpenConflict,
  onOpenException,
  isLocked = false,
  loading,
  totalCount, hasMore = false, loadingMore = false, error,
  onLoadMore, onRetry, serverSort, onSortChange,
}) => {
  const [copiedId, setCopiedId] = useState<string | null>(null);
  const [expandedRowId, setExpandedRowId] = useState<string | null>(null);
  const [sortField, setSortField] = useState<SortField>("date");
  const [sortOrder, setSortOrder] = useState<SortOrder>("desc");
  const scrollRef = useRef<HTMLDivElement>(null);
  const scrolledFocus = useRef<string | null>(null);
  const pendingScroll = useRef<{ id: string; nonce: number; positioned: boolean } | null>(null);
  const lastScrollNonce = useRef<number | null>(null);
  const highlightTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const [activeHighlight, setActiveHighlight] = useState<{ id: string; nonce: number } | null>(null);

  const onRowMount = useCallback((id: string, node: HTMLTableRowElement | null) => {
    const pending = pendingScroll.current;
    if (!node || !pending || pending.id !== id || !pending.positioned || pending.nonce !== scrollRequest?.nonce) return;
    pendingScroll.current = null;
    onScrollConsumed?.(pending.nonce);
    node.scrollIntoView({ behavior: "smooth", block: "center" });
    if (highlightTimer.current) clearTimeout(highlightTimer.current);
    setActiveHighlight({ id, nonce: pending.nonce });
    highlightTimer.current = setTimeout(() => setActiveHighlight(null), 2500);
  }, [onScrollConsumed, scrollRequest]);

  useEffect(() => () => {
    if (highlightTimer.current) clearTimeout(highlightTimer.current);
  }, []);

  const handleCopy = useCallback((text: string, id: string, e?: React.MouseEvent) => {
    e?.stopPropagation();
    navigator.clipboard.writeText(text);
    setCopiedId(id);
    setTimeout(() => setCopiedId(null), 1500);
  }, []);

  const toggleExpanded = useCallback((id: string) => {
    setExpandedRowId((cur) => (cur === id ? null : id));
  }, []);

  const toggleSort = (field: SortField) => {
    if (onSortChange && serverSort) {
      onSortChange(field, serverSort.field === field && serverSort.order === "desc" ? "asc" : "desc");
      return;
    }
    if (sortField === field) {
      setSortOrder(sortOrder === "asc" ? "desc" : "asc");
    } else {
      setSortField(field);
      setSortOrder("desc");
    }
  };

  const sortedRecords = useMemo(() => {
    if (serverSort) return records;
    return [...records].sort((a, b) => {
      let aVal: any = a[sortField];
      let bVal: any = b[sortField];

      if (sortField === "bank_amount" || sortField === "rzp_amount" || sortField === "delta_amount") {
        aVal = parseFloat(aVal || "0");
        bVal = parseFloat(bVal || "0");
      } else if (sortField === "date") {
        aVal = new Date(aVal || 0).getTime();
        bVal = new Date(bVal || 0).getTime();
      } else {
        aVal = (aVal || "").toString().toLowerCase();
        bVal = (bVal || "").toString().toLowerCase();
      }

      if (aVal < bVal) return sortOrder === "asc" ? -1 : 1;
      if (aVal > bVal) return sortOrder === "asc" ? 1 : -1;
      return 0;
    });
  }, [records, sortField, sortOrder, serverSort]);

  // Stable references: a new getItemKey/estimateSize each render makes the
  // virtualizer rebuild all row measurements on every scroll tick.
  const getItemKey = useCallback((i: number) => sortedRecords[i].id, [sortedRecords]);
  const estimateSize = useCallback(() => ROW_HEIGHT, []);
  const getScrollElement = useCallback(() => scrollRef.current, []);

  const virtualizer = useVirtualizer({
    count: sortedRecords.length,
    getScrollElement,
    estimateSize,
    overscan: 8,
    measureElement: measureRow,
    getItemKey,
  });

  // Jump to a record (e.g. from an Audit Assistant citation). The row may not be
  // mounted, so scroll by index; wait until the record is in the current list.
  useEffect(() => {
    if (scrollRequest && scrollRequest.nonce !== lastScrollNonce.current) {
      lastScrollNonce.current = scrollRequest.nonce;
      pendingScroll.current = { ...scrollRequest, positioned: false };
      if (highlightTimer.current) clearTimeout(highlightTimer.current);
      setActiveHighlight(null);
    }
  }, [scrollRequest]);

  useEffect(() => {
    const pending = pendingScroll.current;
    if (!pending || pending.positioned) return;
    const index = sortedRecords.findIndex((r) => r.id === pending.id);
    if (index < 0) return;
    pending.positioned = true;
    virtualizer.scrollToIndex(index, { align: "center" });
    onRowMount(pending.id, document.getElementById(`record-${pending.id}`) as HTMLTableRowElement | null);
  }, [scrollRequest, sortedRecords, virtualizer, onRowMount]);

  // Keep the keyboard-focused row on screen. Only scroll when focus moves (or
  // after a reload remounts the table), so loading the next page or scrolling
  // with the mouse does not pull the view back to the focused row.
  useEffect(() => {
    if (!focusedRecordId) {
      scrolledFocus.current = null;
      return;
    }
    if (scrolledFocus.current === focusedRecordId) return;
    const index = sortedRecords.findIndex((r) => r.id === focusedRecordId);
    if (index < 0) return;
    // Marked as done only once the row was really revealed: right after a
    // reload remounts the table the row is not rendered yet, and the next
    // render may cancel the retries below before they succeed.
    let settle: ReturnType<typeof setTimeout> | undefined;
    const align = () => {
      const row = document.getElementById(`record-${focusedRecordId}`);
      if (!row || !scrollRef.current) return false;
      revealRow(row, scrollRef.current);
      return true;
    };
    const reveal = () => {
      if (!align()) return false;
      scrolledFocus.current = focusedRecordId;
      // After an approve/deny the status cards above the ledger refresh a moment
      // later and can push the row down, so align it once more when that settles.
      settle = setTimeout(align, REVEAL_SETTLE_MS);
      return true;
    };
    let timer: ReturnType<typeof setInterval> | undefined;
    if (!reveal()) {
      // Not mounted by the virtualizer yet: bring it into range, then keep trying
      // to align it for a moment (measuring can take more than one frame).
      virtualizer.scrollToIndex(index, { align: "auto" });
      let tries = 0;
      timer = setInterval(() => {
        if (reveal() || ++tries >= REVEAL_TRIES) clearInterval(timer);
      }, 50);
    }
    return () => {
      clearInterval(timer);
      clearTimeout(settle);
    };
  }, [focusedRecordId, sortedRecords, virtualizer]);

  const virtualItems = virtualizer.getVirtualItems();
  const lastVisibleIndex = virtualItems[virtualItems.length - 1]?.index ?? -1;
  useEffect(() => {
    if (hasMore && !loading && !loadingMore && !error && lastVisibleIndex >= records.length - 10) {
      onLoadMore?.();
    }
  }, [hasMore, loading, loadingMore, error, lastVisibleIndex, records.length, onLoadMore]);
  const totalSize = virtualizer.getTotalSize();
  const paddingTop = virtualItems.length > 0 ? virtualItems[0].start : 0;
  const paddingBottom =
    virtualItems.length > 0 ? totalSize - virtualItems[virtualItems.length - 1].end : 0;

  if (loading && records.length === 0) {
    return (
      <div className="fin-card rounded-lg p-12 text-center text-neutral-400 border border-[#1e222d]">
        <div className="inline-block animate-spin rounded-full h-7 w-7 border-2 border-neutral-300 border-t-transparent mb-3"></div>
        <p className="text-xs font-mono text-neutral-200">Running deterministic 4-tier reconciliation engine...</p>
        <p className="text-[10px] text-neutral-500 font-mono mt-1">Cross-referencing UTRs, fee calculations, Section 194-O TDS & batched settlements</p>
      </div>
    );
  }

  if (records.length === 0 && error) {
    return <div role="alert" className="fin-card rounded-lg p-8 text-amber-300">
      {error} <button onClick={onRetry} className="ml-3 underline">Retry loading records</button>
    </div>;
  }
  if (records.length === 0) {
    return (
      <div className="fin-card rounded-lg p-12 text-center text-neutral-400 border border-[#1e222d]">
        <p className="text-xs font-mono text-neutral-200">No reconciliation records match the selected filter criteria.</p>
        <p className="text-[10px] text-neutral-500 font-mono mt-1">Try switching tabs, clearing search filters, or uploading a statement.</p>
      </div>
    );
  }

  return (
    <div className="fin-card rounded-lg overflow-hidden shadow-xs border border-[#1e222d]">
      {/* Table Top Controls & Record Count */}
      <div className="px-4 py-2.5 bg-[#111318] border-b border-[#1e222d] flex items-center justify-between text-xs font-mono text-neutral-400">
        <div className="flex items-center gap-2">
          <span className="font-semibold text-neutral-200">Reconciliation Ledger</span>
          <span className="text-[10px] text-neutral-300 bg-neutral-900 px-2 py-0.5 rounded border border-neutral-800">
            {records.length} loaded{totalCount != null ? ` of ${totalCount}` : ""}
          </span>
        </div>

        <span className="text-[10px] text-neutral-500">
          {hasMore ? "Scroll to load more records" : "End of current view"}
        </span>
      </div>

      <div ref={scrollRef} role="region" aria-label="Scrollable reconciliation records" tabIndex={0} className="overflow-x-auto max-h-[640px] overflow-y-auto touch-scroll">
        <table
          aria-rowcount={hasMore ? -1 : sortedRecords.length + 1}
          aria-label="Reconciliation ledger"
          className="w-full text-left border-collapse text-xs min-w-[800px] sm:min-w-full"
        >
          <thead className="sticky top-0 bg-[#0c0e12] z-20 border-b border-[#1e222d] text-neutral-400 font-medium uppercase tracking-wider text-[9px] sm:text-[10px]">
            <tr aria-rowindex={1}>
              <th className="py-2.5 px-3 w-8 text-center"></th>
              <th
                onClick={() => toggleSort("date")}
                className="py-2.5 px-3 w-28 cursor-pointer hover:text-neutral-200 select-none transition"
              >
                <div className="flex items-center gap-1">
                  <span>Date</span>
                  <ArrowUpDown className="w-3 h-3 text-neutral-500" />
                </div>
              </th>
              <th
                onClick={() => toggleSort("bank_utr")}
                className="py-2.5 px-3 min-w-[220px] cursor-pointer hover:text-neutral-200 select-none transition"
              >
                <div className="flex items-center gap-1">
                  <span>Bank UTR / Narrative</span>
                  <ArrowUpDown className="w-3 h-3 text-neutral-500" />
                </div>
              </th>
              <th
                onClick={() => toggleSort("bank_amount")}
                className="py-2.5 px-3 text-right w-32 cursor-pointer hover:text-neutral-200 select-none transition"
              >
                <div className="flex items-center justify-end gap-1">
                  <span>Bank Amt</span>
                  <ArrowUpDown className="w-3 h-3 text-neutral-500" />
                </div>
              </th>
              <th className="py-2.5 px-3 w-40">RZP Settlement ID</th>
              <th
                onClick={() => toggleSort("rzp_amount")}
                className="py-2.5 px-3 text-right w-36 cursor-pointer hover:text-neutral-200 select-none transition"
              >
                <div className="flex items-center justify-end gap-1">
                  <span>RZP Net (Gross)</span>
                  <ArrowUpDown className="w-3 h-3 text-neutral-500" />
                </div>
              </th>
              <th
                onClick={() => toggleSort("delta_amount")}
                className="py-2.5 px-3 text-right w-28 cursor-pointer hover:text-neutral-200 select-none transition"
              >
                <div className="flex items-center justify-end gap-1">
                  <span>Delta</span>
                  <ArrowUpDown className="w-3 h-3 text-neutral-500" />
                </div>
              </th>
              <th className="py-2.5 px-3 w-40 text-center">Status & Diagnostic</th>
              <th className="py-2.5 px-3 text-right w-24">Actions</th>
            </tr>
          </thead>
          {paddingTop > 0 && (
            <tbody aria-hidden="true">
              <tr>
                <td colSpan={SPACER_COLSPAN} style={{ height: `${paddingTop}px`, padding: 0, border: 0 }} />
              </tr>
            </tbody>
          )}
          {virtualItems.map((vi) => {
              const r = sortedRecords[vi.index];
              return (
                <LedgerRow
                  key={r.id}
                  r={r}
                  index={vi.index}
                  isFocused={focusedRecordId === r.id}
                  isHighlighted={activeHighlight?.id === r.id}
                  highlightNonce={activeHighlight?.id === r.id ? activeHighlight.nonce : undefined}
                  onRowMount={onRowMount}
                  isExpanded={expandedRowId === r.id}
                  copiedKey={copiedId === `utr-${r.id}` || copiedId === `setl-${r.id}` ? copiedId : null}
                  measureRef={virtualizer.measureElement}
                  onToggle={toggleExpanded}
                  onCopy={handleCopy}
                  onApprove={onApprove}
                  onDeny={onDeny}
                  onOpenConflict={onOpenConflict}
                  onOpenException={onOpenException}
                  isLocked={isLocked}
                />
              );
            })}
          {paddingBottom > 0 && (
            <tbody aria-hidden="true">
              <tr>
                <td colSpan={SPACER_COLSPAN} style={{ height: `${paddingBottom}px`, padding: 0, border: 0 }} />
              </tr>
            </tbody>
          )}
        </table>
      </div>

      <div aria-live="polite" className="px-4 py-2.5 bg-[#0c0e12] border-t border-[#1e222d] text-xs font-mono text-neutral-400">
        {sortedRecords.length} loaded{totalCount != null ? ` of ${totalCount}` : ""}
        {error ? <span role="alert" className="ml-3 text-amber-300">{error}
          <button onClick={onRetry} className="ml-2 underline">Retry next page</button>
        </span> : hasMore && <button disabled={loadingMore} onClick={onLoadMore} className="ml-3 underline disabled:opacity-50">
          {loadingMore ? "Loading more records..." : "Load more records"}
        </button>}
      </div>
    </div>
  );
};
