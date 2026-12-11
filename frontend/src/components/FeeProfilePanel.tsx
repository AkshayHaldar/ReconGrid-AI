import React, { useEffect, useState } from "react";
import { Plus, SlidersHorizontal, Trash2 } from "lucide-react";
import { FeeProfile, fetchFeeProfile, percentToRate, rateToPercent, saveFeeProfile } from "@/lib/feeProfile";

interface DraftRule {
  name: string;
  percent: string;
  flat: string;
}

const SOURCE_LABEL: Record<FeeProfile["source"], string> = {
  batch: "Custom for this batch",
  global: "Using the global profile",
  default: "Standard 2% + GST",
};

const inputClass = "bg-[#0c0e12] border border-[#282e3d] rounded px-2 py-1 text-neutral-100";
const buttonClass =
  "flex items-center gap-1 px-2 py-0.5 rounded border border-[#282e3d] bg-[#151820] hover:bg-[#1c202b] text-neutral-300 disabled:opacity-50";

export const FeeProfilePanel: React.FC<{ batchId?: string }> = ({ batchId = "default" }) => {
  const [open, setOpen] = useState(false);
  const [profile, setProfile] = useState<FeeProfile | null>(null);
  const [rules, setRules] = useState<DraftRule[]>([]);
  const [applyTds, setApplyTds] = useState(true);
  const [gstPercent, setGstPercent] = useState("18");
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");

  const show = (data: FeeProfile) => {
    setProfile(data);
    setRules(data.rules.map((r) => ({ name: r.name, percent: rateToPercent(r.mdr_rate), flat: r.flat_fee })));
    setApplyTds(data.apply_tds_194o);
    setGstPercent(rateToPercent(data.gst_rate));
  };

  useEffect(() => {
    let cancelled = false;
    setProfile(null);
    setMessage("");
    if (!open) return;
    fetchFeeProfile(batchId)
      .then((data) => {
        if (!cancelled) show(data);
      })
      .catch((error: Error) => {
        if (!cancelled) setMessage(error.message);
      });
    return () => {
      cancelled = true;
    };
  }, [batchId, open]);

  const update = (index: number, change: Partial<DraftRule>) =>
    setRules((current) => current.map((rule, i) => (i === index ? { ...rule, ...change } : rule)));

  const save = async (draft: DraftRule[]) => {
    if (!profile) return;
    setBusy(true);
    setMessage("");
    try {
      if (draft.some((rule) => Number(rule.percent) > 10)) throw new Error("MDR % must be 10 or less.");
      if (Number(gstPercent) > 28) throw new Error("GST % must be 28 or less.");
      const payload = draft.map((rule) => ({
        name: rule.name.trim(),
        mdr_rate: percentToRate(rule.percent),
        flat_fee: rule.flat.trim() || "0",
      }));
      show(await saveFeeProfile(batchId, payload, applyTds, percentToRate(gstPercent)));
      setMessage("Saved. The rules apply to reconciliation runs from now on.");
    } catch (error) {
      setMessage((error as Error).message);
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="fin-card rounded-lg p-3 shadow-xs space-y-2 text-[11px] font-mono text-neutral-400">
      <button
        type="button"
        className="flex w-full items-center justify-between gap-2 text-left"
        aria-expanded={open}
        onClick={() => setOpen(!open)}
      >
        <span className="flex items-center gap-2">
          <SlidersHorizontal className="w-3.5 h-3.5" />
          <span className="font-medium text-neutral-200">Merchant Fee Profile</span>
        </span>
        <span>{!open ? "Configure" : profile ? SOURCE_LABEL[profile.source] : "Loading"}</span>
      </button>

      {open && profile && (
        <form
          className="space-y-2"
          onSubmit={(event) => {
            event.preventDefault();
            void save(rules);
          }}
        >
          {rules.map((rule, index) => (
            <div key={index} className="flex flex-wrap items-end gap-2">
              <label className="flex flex-col gap-0.5">
                Rule name
                <input
                  className={inputClass}
                  value={rule.name}
                  required
                  maxLength={60}
                  onChange={(e) => update(index, { name: e.target.value })}
                />
              </label>
              <label className="flex flex-col gap-0.5">
                MDR %
                <input
                  className={`${inputClass} w-24`}
                  value={rule.percent}
                  required
                  inputMode="decimal"
                  onChange={(e) => update(index, { percent: e.target.value })}
                />
              </label>
              <label className="flex flex-col gap-0.5">
                Flat fee (INR)
                <input
                  className={`${inputClass} w-24`}
                  value={rule.flat}
                  inputMode="decimal"
                  onChange={(e) => update(index, { flat: e.target.value })}
                />
              </label>
              <button
                type="button"
                className={buttonClass}
                aria-label={`Remove rule ${index + 1}`}
                disabled={rules.length === 1}
                onClick={() => setRules(rules.filter((_, i) => i !== index))}
              >
                <Trash2 className="w-3 h-3" />
              </button>
            </div>
          ))}
          <label className="flex flex-col gap-0.5">
            GST % on fees
            <input
              className={`${inputClass} w-24`}
              value={gstPercent}
              required
              inputMode="decimal"
              onChange={(e) => setGstPercent(e.target.value)}
            />
          </label>
          <label className="flex items-center gap-1 cursor-pointer">
            <input type="checkbox" checked={applyTds} onChange={(e) => setApplyTds(e.target.checked)} />
            <span>Expect 1% TDS u/s 194-O</span>
          </label>
          <div className="flex flex-wrap gap-2">
            <button
              type="button"
              className={buttonClass}
              disabled={rules.length >= 10}
              onClick={() => setRules([...rules, { name: "", percent: "0", flat: "0" }])}
            >
              <Plus className="w-3 h-3" /> Add rule
            </button>
            <button type="submit" className={buttonClass} disabled={busy}>
              {busy ? "Saving" : "Save for this batch"}
            </button>
            {profile.source === "batch" && (
              <button type="button" className={buttonClass} disabled={busy} onClick={() => void save([])}>
                Remove batch profile
              </button>
            )}
          </div>
        </form>
      )}

      {open && message && <div role="status">{message}</div>}
    </div>
  );
};
