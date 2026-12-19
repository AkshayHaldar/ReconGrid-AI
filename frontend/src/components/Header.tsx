import React, { useEffect, useRef, useState } from "react";
import { formatFiscalPeriod, formatPeriodLabel, formatDate } from "@/lib/formatters";
import { fetchGatewayHealth } from "@/lib/api";
import { GATEWAY_POLL_MS, formatRelative, pulseView } from "@/lib/gatewayPulse";
import { GatewayHealth } from "@/lib/types";
import { GatewayPulseDrawer } from "./GatewayPulseDrawer";
import { BankAccount } from "@/lib/types";
import {
  UploadCloud,
  Building2,
  Calendar,
  Zap,
  HelpCircle,
  FileText,
  Activity,
  CheckCircle2,
  X,
  Keyboard,
  Lock,
  ShieldCheck,
} from "lucide-react";

interface HeaderProps {
  selectedBank: string;
  onBankChange: (b: string) => void;
  onOpenUpload: () => void;
  onOpenSync: () => void;
  onToggleQa: () => void;
  isQaOpen: boolean;
  onExportTally?: () => void;
  onExportXlsx?: () => void;
  /** The active batch's date. The fiscal period follows it, or today when it is missing. */
  periodDate?: string | Date | null;
  /** Month-end close: opens the sign-off modal. The button is hidden once the batch is locked. */
  onOpenSignOff?: () => void;
  /** The batch was signed off, so the ledger is read-only. */
  isLocked?: boolean;
  lockedBy?: string | null;
  lockedAt?: string | null;
  lockNote?: string | null;
  accounts?: BankAccount[];
  onCreateAccount?: (input: { name: string; bank_name: string; account_number_last4: string; ifsc?: string }) => Promise<void>;
}

export const Header: React.FC<HeaderProps> = ({
  selectedBank,
  onBankChange,
  onOpenUpload,
  onOpenSync,
  onToggleQa,
  isQaOpen,
  onExportTally,
  onExportXlsx,
  periodDate,
  onOpenSignOff,
  isLocked = false,
  lockedBy,
  lockedAt,
  lockNote,
  accounts = [],
  onCreateAccount,
}) => {
  const [showShortcuts, setShowShortcuts] = useState(false);
  const [health, setHealth] = useState<GatewayHealth | null>(null);
  const [accountFormOpen, setAccountFormOpen] = useState(false);
  const [accountForm, setAccountForm] = useState({ name: "", bank_name: "", account_number_last4: "", ifsc: "" });
  const [accountSaving, setAccountSaving] = useState(false);
  const [accountError, setAccountError] = useState<string | null>(null);
  const [healthFailed, setHealthFailed] = useState(false);
  const [pulseOpen, setPulseOpen] = useState(false);
  const latestPoll = useRef(0);

  // Heartbeat: ask the backend for webhook health now and every 30 seconds.
  useEffect(() => {
    const controller = new AbortController();
    const poll = async () => {
      const pollId = ++latestPoll.current; // a slow older poll must not overwrite a newer answer
      try {
        const next = await fetchGatewayHealth(controller.signal);
        if (pollId !== latestPoll.current) return;
        setHealth(next);
        setHealthFailed(false);
      } catch {
        if (!controller.signal.aborted && pollId === latestPoll.current) setHealthFailed(true);
      }
    };
    poll();
    const timer = setInterval(poll, GATEWAY_POLL_MS);
    return () => {
      controller.abort();
      clearInterval(timer);
    };
  }, []);

  const pulse = pulseView(health, healthFailed);

  return (
    <>
      <header className="border-b border-[#1e222d] bg-[#090a0f]/95 backdrop-blur-md sticky top-0 z-30 px-3 sm:px-6 lg:px-8 py-2 transition-all">
        <div className="w-full max-w-[1920px] mx-auto flex flex-wrap xl:flex-nowrap items-center justify-between gap-x-3 gap-y-2">
          {/* Brand & Workspace Identity */}
          <div className="flex items-center justify-between xl:justify-start gap-3 w-full xl:w-auto min-w-0">
            <div className="flex items-center gap-3 min-w-0">
              <div className="w-8 h-8 shrink-0 rounded-md bg-[#161922] border border-[#282e3d] flex items-center justify-center text-neutral-100 font-semibold text-xs sm:text-sm font-mono tracking-tight shadow-xs">
                RG
              </div>

              <div className="min-w-0">
                <div className="flex items-center gap-2">
                  <h1 className="text-sm sm:text-base leading-tight font-semibold text-neutral-100 tracking-tight font-sans">
                    ReconGrid
                  </h1>
                  <span className="px-1.5 py-0.5 rounded bg-neutral-900 text-neutral-400 border border-neutral-800 text-[9px] sm:text-[10px] font-mono tracking-tight font-medium">
                    SETTLEMENT CONSOLE
                  </span>
                </div>
                <p className="hidden sm:block text-[11px] leading-tight text-neutral-400 font-sans truncate max-w-[240px] sm:max-w-sm">
                  Automated Settlement Reconciliation & Variance Audit
                </p>
              </div>
            </div>

            {/* Gateway pulse (Mobile / Tablet) */}
            <button
              onClick={() => setPulseOpen(true)}
              className="flex sm:hidden items-center gap-1.5 px-2 py-0.5 rounded bg-neutral-900 border border-neutral-800 text-[9px] font-mono text-neutral-300 cursor-pointer"
              aria-label={`Gateway webhook status: ${pulse.label}. Open activity`}
            >
              <span className={`w-1.5 h-1.5 rounded-full ${pulse.dotClass}`}></span>
              <span>{pulse.label}</span>
            </button>
          </div>

          {/* Controls & Action Center */}
          <div className="flex flex-wrap xl:flex-nowrap items-center gap-2 w-full xl:w-auto min-w-0">
            {/* Gateway webhook pulse: opens the activity drawer */}
            <button
              onClick={() => setPulseOpen(true)}
              className="hidden sm:flex items-center gap-1.5 px-2.5 py-1.5 bg-[#111318] hover:bg-[#161922] border border-[#1e222d] hover:border-neutral-700 rounded-md text-[10px] font-mono shrink-0 transition cursor-pointer"
              title={health?.message ?? "Gateway webhook status"}
              aria-label={`Gateway webhook status: ${pulse.label}. Open activity`}
            >
              <span className="relative flex w-1.5 h-1.5">
                {pulse.key === "live" && (
                  <span className={`absolute inline-flex h-full w-full rounded-full opacity-60 animate-ping ${pulse.dotClass}`}></span>
                )}
                <span className={`relative inline-flex w-1.5 h-1.5 rounded-full ${pulse.dotClass}`}></span>
              </span>
              <span className={pulse.textClass}>Gateway {pulse.label}</span>
              {health?.last_verified_at && pulse.key !== "warning" && (
                <span className="hidden 2xl:inline text-neutral-500" suppressHydrationWarning>
                  {formatRelative(health.last_verified_at)}
                </span>
              )}
            </button>

            {/* Fiscal Accounting Period (follows the active batch date) */}
            <div className="hidden md:flex items-center gap-1.5 px-2.5 py-1.5 bg-[#111318] border border-[#1e222d] rounded-md text-xs text-neutral-300 font-mono shrink-0">
              <Calendar className="w-3.5 h-3.5 text-neutral-400" />
              <span suppressHydrationWarning>{formatFiscalPeriod(periodDate)}</span>
            </div>

            {/* Bank Account Selector */}
            <div className="flex items-center gap-1.5 px-2.5 py-1.5 bg-[#111318] border border-[#1e222d] hover:border-neutral-700 rounded-md text-xs text-neutral-300 w-full sm:w-[190px] 2xl:w-[260px] min-w-0 flex-1 sm:flex-initial sm:shrink-0 transition">
              <Building2 className="w-3.5 h-3.5 text-neutral-400 shrink-0" />
              <select
                value={selectedBank}
                onChange={(e) => onBankChange(e.target.value)}
                className="bg-transparent border-none text-[11px] sm:text-xs text-neutral-200 focus:outline-none cursor-pointer font-medium font-sans w-full truncate pr-1"
                aria-label="Select Bank Account Ledger"
              >
                <option value="ALL" className="bg-[#111318] text-neutral-200">
                  All Accounts (Consolidated ₹ Ledger)
                </option>
                <option value="HDFC" className="bg-[#111318] text-neutral-200">HDFC Current A/c **4019 (Primary Payouts)</option>
                <option value="ICICI" className="bg-[#111318] text-neutral-200">ICICI Current A/c **9122 (E-Collect)</option>
                <option value="SBI" className="bg-[#111318] text-neutral-200">State Bank of India A/c **3301 (Statutory)</option>
                <option value="AXIS" className="bg-[#111318] text-neutral-200">Axis Current A/c **7712 (Direct)</option>
                {accounts.map((account) => <option key={account.id} value={account.id} className="bg-[#111318] text-neutral-200">{account.bank_name} A/c **{account.account_number_last4} ({account.name})</option>)}
              </select>
              {onCreateAccount && <button type="button" onClick={() => { setAccountError(null); setAccountFormOpen(true); }} className="ml-2 text-[10px] underline">Add</button>}
            </div>

            {accountFormOpen && onCreateAccount && (
              <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/70 p-4" role="dialog" aria-modal="true" aria-label="Add bank account">
                <form className="w-full max-w-sm space-y-3 rounded-lg border border-neutral-700 bg-[#111318] p-5" onSubmit={async (event) => {
                  event.preventDefault();
                  if (!/^\d{4}$/.test(accountForm.account_number_last4)) { setAccountError("Enter exactly four account-number digits."); return; }
                  setAccountSaving(true); setAccountError(null);
                  try { await onCreateAccount({ ...accountForm, ifsc: accountForm.ifsc || undefined }); setAccountFormOpen(false); setAccountForm({ name: "", bank_name: "", account_number_last4: "", ifsc: "" }); }
                  catch (error) { setAccountError(error instanceof Error ? error.message : "Unable to create the account."); }
                  finally { setAccountSaving(false); }
                }}>
                  <h2 className="text-sm font-semibold">Add bank account</h2>
                  {([['name','Account name'],['bank_name','Bank name'],['account_number_last4','Last 4 digits'],['ifsc','IFSC (optional)']] as const).map(([key, label]) => <label key={key} className="block text-xs text-neutral-300">{label}<input required={key !== 'ifsc'} value={accountForm[key]} maxLength={key === 'account_number_last4' ? 4 : undefined} onChange={(e) => setAccountForm((current) => ({ ...current, [key]: e.target.value }))} className="mt-1 w-full rounded border border-neutral-700 bg-neutral-900 px-2 py-1.5 text-sm" /></label>)}
                  {accountError && <p role="alert" className="text-xs text-rose-300">{accountError}</p>}
                  <div className="flex justify-end gap-2"><button type="button" disabled={accountSaving} onClick={() => setAccountFormOpen(false)} className="rounded border border-neutral-700 px-3 py-1.5 text-xs">Cancel</button><button type="submit" disabled={accountSaving} className="rounded bg-neutral-100 px-3 py-1.5 text-xs font-semibold text-neutral-900 disabled:opacity-50">{accountSaving ? 'Saving…' : 'Save account'}</button></div>
                </form>
              </div>
            )}

            {/* Action Buttons: quiet helpers first, the main action (Upload) last */}
            <div className="flex flex-wrap xl:flex-nowrap items-center gap-1.5 w-full sm:w-auto min-w-0 sm:ml-auto xl:ml-0">
              {/* Keyboard Shortcuts Trigger */}
              <button
                onClick={() => setShowShortcuts(true)}
                className="p-1.5 bg-[#111318] hover:bg-[#161922] border border-[#1e222d] hover:border-neutral-700 text-neutral-400 hover:text-neutral-200 rounded-md transition cursor-pointer"
                title="Keyboard Shortcuts Cheat Sheet"
                aria-label="Keyboard Shortcuts"
              >
                <Keyboard className="w-3.5 h-3.5" />
              </button>

              {/* Settlement Q&A Copilot Toggle */}
              <button
                onClick={onToggleQa}
                className={`flex items-center justify-center gap-1.5 px-2.5 2xl:px-3 py-1.5 rounded-md text-xs font-medium transition border whitespace-nowrap cursor-pointer ${
                  isQaOpen
                    ? "bg-neutral-800 text-white border-neutral-600 shadow-xs"
                    : "bg-[#111318] hover:bg-[#161922] text-neutral-300 border-[#1e222d] hover:border-neutral-700"
                }`}
                title="Audit Assistant (press ?)"
                aria-label="Audit Assistant"
                aria-pressed={isQaOpen}
              >
                <HelpCircle className="w-3.5 h-3.5 text-neutral-400" />
                <span className="hidden 2xl:inline">Audit Assistant</span>
                <span className="hidden 2xl:inline text-[9px] font-mono text-neutral-400 bg-neutral-900 px-1 py-0.2 rounded border border-neutral-800">
                  ?
                </span>
              </button>

              {/* Gateway Sync & Synthetic Seeder (ghost, icon only) */}
              <button
                onClick={onOpenSync}
                className="p-1.5 bg-transparent hover:bg-[#161922] border border-transparent hover:border-[#1e222d] text-amber-400 rounded-md transition cursor-pointer"
                title="Razorpay Gateway API Sync & 60-Transaction Test Seeder"
                aria-label="Sync / Seed"
              >
                <Zap className="w-3.5 h-3.5" />
              </button>

              {/* Tally Prime XML export (outline) */}
              {onExportTally && (
                <button
                  onClick={onExportTally}
                  className="flex items-center justify-center gap-1.5 px-2.5 sm:px-3 py-1.5 bg-transparent hover:bg-[#161922] border border-neutral-700 hover:border-neutral-500 text-neutral-200 hover:text-white rounded-md text-xs font-medium transition whitespace-nowrap cursor-pointer"
                  title="Download matched settlements as Tally Prime journal vouchers (XML)"
                  aria-label="Export to Tally (XML)"
                >
                  <FileText className="w-3.5 h-3.5 text-neutral-400" />
                  <span className="hidden sm:inline">Export to Tally (XML)</span>
                </button>
              )}

              {/* Excel workbook export (outline) */}
              {onExportXlsx && (
                <button
                  onClick={onExportXlsx}
                  className="flex items-center justify-center gap-1.5 px-2.5 sm:px-3 py-1.5 bg-transparent hover:bg-[#161922] border border-neutral-700 hover:border-neutral-500 text-neutral-200 hover:text-white rounded-md text-xs font-medium transition whitespace-nowrap cursor-pointer"
                  title="Download a styled Excel workbook with summary, ledger and exceptions"
                  aria-label="Export Excel (.xlsx)"
                >
                  <FileText className="w-3.5 h-3.5 text-neutral-400" />
                  <span className="hidden sm:inline">Export Excel (.xlsx)</span>
                </button>
              )}

              {/* Month-end close (outline); replaced by the certificate strip once locked */}
              {onOpenSignOff && !isLocked && (
                <button
                  onClick={onOpenSignOff}
                  className="flex items-center justify-center gap-1.5 px-2.5 sm:px-3 py-1.5 bg-transparent hover:bg-[#161922] border border-neutral-700 hover:border-neutral-500 text-neutral-200 hover:text-white rounded-md text-xs font-medium transition whitespace-nowrap cursor-pointer"
                  title="Verify the audit pre-flight checks and freeze this period"
                  aria-label="Close & Sign Off Period"
                >
                  <ShieldCheck className="w-3.5 h-3.5 text-neutral-400" />
                  <span className="hidden lg:inline">Close &amp; Sign Off Period</span>
                </button>
              )}

              {/* Upload Bank Statement (primary) */}
              <button
                onClick={onOpenUpload}
                disabled={isLocked}
                title={isLocked ? "This period is locked. Uploads are rejected." : undefined}
                className="flex-1 sm:flex-initial flex items-center justify-center gap-1.5 px-3 py-1.5 bg-neutral-100 hover:bg-white text-neutral-900 rounded-md text-xs font-semibold shadow-xs transition transform active:scale-98 whitespace-nowrap cursor-pointer disabled:opacity-40 disabled:cursor-not-allowed"
              >
                {isLocked ? <Lock className="w-3.5 h-3.5" /> : <UploadCloud className="w-3.5 h-3.5" />}
                <span>Upload Statement</span>
              </button>
            </div>
          </div>
        </div>

        {/* Institutional certificate badge for a signed-off period */}
        {isLocked && (
          <div
            data-testid="lock-certificate"
            className="w-full max-w-[1920px] mx-auto mt-2 flex flex-wrap items-center gap-x-3 gap-y-1 px-3 py-1.5 rounded-md border border-emerald-800/60 bg-emerald-950/30 text-emerald-200"
          >
            <span className="flex items-center gap-1.5 text-xs font-semibold font-mono">
              <Lock className="w-3.5 h-3.5 text-emerald-400" />
              <span suppressHydrationWarning>{formatPeriodLabel(periodDate)}</span> • LOCKED &amp; SIGNED (Audit Immutable)
            </span>
            <span className="text-[11px] text-emerald-300/80 font-sans" suppressHydrationWarning>
              Signed off by {lockedBy || "unknown"}
              {lockedAt ? ` on ${formatDate(lockedAt)}` : ""}
              {lockNote ? ` · ${lockNote}` : ""}
            </span>
          </div>
        )}
      </header>

      <GatewayPulseDrawer open={pulseOpen} health={health} onClose={() => setPulseOpen(false)} />

      {/* Keyboard Shortcuts Cheat Sheet Modal */}
      {showShortcuts && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/75 backdrop-blur-xs p-4">
          <div className="bg-[#111318] border border-[#1e222d] rounded-xl max-w-md w-full p-4 shadow-2xl animate-in fade-in zoom-in-95 duration-150">
            <div className="flex items-center justify-between pb-3 border-b border-[#1e222d] mb-3">
              <div className="flex items-center gap-2">
                <Keyboard className="w-4 h-4 text-neutral-300" />
                <h3 className="text-sm font-semibold text-neutral-100 font-sans">
                  Keyboard Shortcuts & Controls
                </h3>
              </div>
              <button
                onClick={() => setShowShortcuts(false)}
                className="p-1 text-neutral-400 hover:text-neutral-200 rounded-md hover:bg-neutral-800 transition cursor-pointer"
              >
                <X className="w-4 h-4" />
              </button>
            </div>

            <div className="space-y-2 text-xs font-mono">
              <div className="flex items-center justify-between py-1.5 px-2 bg-[#151820] rounded border border-[#1e222d]">
                <span className="text-neutral-300">Focus Ledger Search</span>
                <span className="kbd-chip">/</span>
              </div>
              <div className="flex items-center justify-between py-1.5 px-2 bg-[#151820] rounded border border-[#1e222d]">
                <span className="text-neutral-300">Toggle Audit Assistant</span>
                <span className="kbd-chip">?</span>
              </div>
              <div className="flex items-center justify-between py-1.5 px-2 bg-[#151820] rounded border border-[#1e222d]">
                <span className="text-neutral-300">Switch Filter Tabs</span>
                <div className="flex gap-1">
                  <span className="kbd-chip">1</span>
                  <span className="kbd-chip">2</span>
                  <span className="kbd-chip">3</span>
                  <span className="kbd-chip">4</span>
                  <span className="kbd-chip">5</span>
                </div>
              </div>
              <div className="flex items-center justify-between py-1.5 px-2 bg-[#151820] rounded border border-[#1e222d]">
                <span className="text-neutral-300">Close Drawer / Modal</span>
                <span className="kbd-chip">Esc</span>
              </div>
            </div>

            <div className="mt-4 pt-3 border-t border-[#1e222d] text-right">
              <button
                onClick={() => setShowShortcuts(false)}
                className="px-3 py-1.5 bg-neutral-800 hover:bg-neutral-700 text-neutral-200 rounded text-xs transition cursor-pointer"
              >
                Close
              </button>
            </div>
          </div>
        </div>
      )}
    </>
  );
};
