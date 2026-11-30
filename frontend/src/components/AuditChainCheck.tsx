import React, { useEffect, useId, useRef, useState } from "react";
import { Download, ShieldCheck, X } from "lucide-react";
import { auditCertificateUrl, verifyAuditChain } from "@/lib/api";
import { auditVerdict, trapTabTarget } from "@/lib/auditChain";
import { AuditChainResult } from "@/lib/types";

/** Runs the SHA-256 audit chain check of a batch and shows the verdict, details and certificate download. */
export const AuditChainCheck: React.FC<{ batchId: string }> = ({ batchId }) => {
  const [result, setResult] = useState<AuditChainResult | null>(null);
  const [checkedAt, setCheckedAt] = useState("");
  const [checking, setChecking] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [open, setOpen] = useState(false);
  const titleId = useId();
  const closeRef = useRef<HTMLButtonElement>(null);
  const dialogRef = useRef<HTMLDivElement>(null);
  const verifyRef = useRef<HTMLButtonElement>(null);

  const verify = async () => {
    setChecking(true);
    setError(null);
    // A verdict from an earlier run must not stay on screen if this one fails.
    setResult(null);
    try {
      setResult(await verifyAuditChain(batchId));
      setCheckedAt(new Date().toLocaleString("en-IN"));
      setOpen(true);
    } catch {
      setError("Could not verify the audit chain. Please retry.");
    } finally {
      setChecking(false);
    }
  };

  useEffect(() => {
    if (!open) return;
    // The verify button is disabled while checking, so the browser may have dropped focus to the body.
    const active = document.activeElement;
    const opener = active instanceof HTMLElement && active !== document.body ? active : verifyRef.current;
    closeRef.current?.focus();
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        setOpen(false);
        return;
      }
      if (e.key !== "Tab" || !dialogRef.current) return;
      // Keep Tab inside the dialog while it is open.
      const focusable = Array.from(dialogRef.current.querySelectorAll<HTMLElement>("button:not([disabled]), a[href]"));
      const target = trapTabTarget(focusable.indexOf(document.activeElement as HTMLElement), focusable.length, e.shiftKey);
      if (target === null) return;
      e.preventDefault();
      focusable[target].focus();
    };
    window.addEventListener("keydown", onKey);
    return () => {
      window.removeEventListener("keydown", onKey);
      opener?.focus?.();
    };
  }, [open]);

  const verdict = result ? auditVerdict(result) : null;
  const rows: Array<[string, string]> = result
    ? [
        ["Batch", batchId],
        ["Verified records", `${result.verified_records} / ${result.total_records}`],
        ["Chain head", result.chain_head ?? "--"],
        ...(result.tampered
          ? ([
              ["Failed at record", result.failed_at_id ?? "--"],
              ["Reason", result.reason ?? "--"],
              ["Expected hash", result.expected_hash ?? "--"],
              ["Stored hash", result.actual_hash ?? "--"],
            ] as Array<[string, string]>)
          : []),
        ["Checked", checkedAt],
      ]
    : [];

  return (
    <div className="flex flex-wrap items-center justify-end gap-2 text-xs">
      {error && (
        <span role="alert" className="text-amber-300">
          {error}
        </span>
      )}
      {verdict && (
        <button
          type="button"
          onClick={() => setOpen(true)}
          title="Show audit chain details"
          className={`px-2 py-1 rounded border font-mono text-[11px] font-semibold cursor-pointer ${verdict.badgeClass}`}
        >
          {verdict.label}
        </button>
      )}
      <button
        ref={verifyRef}
        type="button"
        onClick={verify}
        disabled={checking}
        className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-md border border-neutral-700 hover:border-neutral-500 hover:bg-[#161922] disabled:opacity-50 text-neutral-200 font-medium transition cursor-pointer"
      >
        <ShieldCheck className="w-3.5 h-3.5 text-neutral-400" />
        {checking ? "Verifying..." : "Verify audit chain"}
      </button>

      {open && result && verdict && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/75 backdrop-blur-xs p-3 sm:p-4"
          onMouseDown={(e) => {
            if (e.target === e.currentTarget) setOpen(false);
          }}
        >
          <div
            ref={dialogRef}
            role="dialog"
            aria-modal="true"
            aria-labelledby={titleId}
            className="bg-surface-300 border border-surface-border rounded-xl max-w-lg w-full max-h-[90vh] flex flex-col overflow-hidden shadow-2xl"
          >
            <div className="p-4 bg-surface border-b border-surface-border flex items-center justify-between gap-3 shrink-0">
              <h3 id={titleId} className="flex items-center gap-2 text-sm font-semibold text-neutral-100">
                SHA-256 Audit Chain
                <span className={`px-1.5 py-0.5 rounded border font-mono text-[10px] ${verdict.badgeClass}`}>
                  {verdict.label}
                </span>
              </h3>
              <button
                ref={closeRef}
                type="button"
                onClick={() => setOpen(false)}
                aria-label="Close audit chain details"
                className="text-neutral-400 hover:text-neutral-200 p-1.5 rounded-md hover:bg-neutral-800 cursor-pointer"
              >
                <X className="w-4 h-4" />
              </button>
            </div>
            <dl className="p-4 space-y-2.5 overflow-y-auto">
              {rows.map(([label, value]) => (
                <div key={label} className="flex items-baseline justify-between gap-4">
                  <dt className="text-neutral-400 shrink-0">{label}</dt>
                  <dd className="text-neutral-100 text-right break-all font-mono text-[11px]">{value}</dd>
                </div>
              ))}
            </dl>
            {verdict.canDownload && (
              <div className="p-4 bg-surface border-t border-surface-border flex justify-end shrink-0">
                <a
                  href={auditCertificateUrl(batchId)}
                  download
                  className="inline-flex items-center gap-2 px-4 py-2 rounded-md bg-neutral-100 hover:bg-white text-neutral-900 font-semibold"
                >
                  <Download className="w-3.5 h-3.5" />
                  Download Certificate (.json)
                </a>
              </div>
            )}
          </div>
        </div>
      )}
    </div>
  );
};
