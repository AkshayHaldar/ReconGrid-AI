/**
 * Single-key dashboard shortcuts, kept free of React and the DOM so the key
 * mapping and the row focus moves can be unit tested.
 */

export type LedgerShortcut =
  | { type: "search" }
  | { type: "assistant" }
  | { type: "tab"; tab: string }
  | { type: "move"; delta: 1 | -1 }
  | { type: "approve" }
  | { type: "deny" }
  | { type: "clearFocus" };

export interface ShortcutKey {
  key: string;
  ctrlKey?: boolean;
  metaKey?: boolean;
  altKey?: boolean;
  shiftKey?: boolean;
  repeat?: boolean;
}

export interface ShortcutContext {
  /** A modal, drawer or other dialog is open on top of the ledger. */
  overlayOpen: boolean;
  /** A ledger row already has keyboard focus. */
  rowFocused: boolean;
}

export const TAB_KEYS: Record<string, string> = {
  "1": "ALL",
  "2": "MATCHED",
  "3": "SUGGESTED",
  "4": "CONFLICT",
  "5": "EXCEPTION",
  "6": "PENDING_SETTLEMENT_DATA",
};

const TYPING_TAGS = new Set(["INPUT", "TEXTAREA", "SELECT"]);

/** True while the user is typing somewhere, so letters must reach the field. */
export function isTypingTarget(target: { tagName?: string; isContentEditable?: boolean } | null): boolean {
  if (!target) return false;
  return TYPING_TAGS.has(target.tagName ?? "") || Boolean(target.isContentEditable);
}

/** Maps a keydown to a dashboard shortcut, or null when the key is not ours. */
export function ledgerShortcut(e: ShortcutKey, ctx: ShortcutContext): LedgerShortcut | null {
  // Ctrl/Cmd/Alt combos belong to the browser (Ctrl+D, Cmd+A, Ctrl+K ...).
  if (e.ctrlKey || e.metaKey || e.altKey) return null;
  // Nothing fires behind an open dialog; the dialog handles its own keys.
  if (ctx.overlayOpen) return null;

  if (e.key === "/") return { type: "search" };
  if (e.key === "?") return { type: "assistant" };
  if (TAB_KEYS[e.key]) return { type: "tab", tab: TAB_KEYS[e.key] };

  // Arrow keys keep scrolling the page until a row has been picked with J/K.
  if (e.key === "ArrowDown") return ctx.rowFocused ? { type: "move", delta: 1 } : null;
  if (e.key === "ArrowUp") return ctx.rowFocused ? { type: "move", delta: -1 } : null;
  if (e.key === "Escape") return ctx.rowFocused ? { type: "clearFocus" } : null;

  // Shift+letter is left free (multi-row selection is out of scope).
  if (e.shiftKey || e.key.length !== 1) return null;
  switch (e.key.toLowerCase()) {
    case "j":
      return { type: "move", delta: 1 };
    case "k":
      return { type: "move", delta: -1 };
    case "a":
      // A held key must not approve again on auto-repeat.
      return ctx.rowFocused && !e.repeat ? { type: "approve" } : null;
    case "d":
      return ctx.rowFocused && !e.repeat ? { type: "deny" } : null;
    default:
      return null;
  }
}

/** Next focused row id after J/K. With nothing focused yet, starts at the first row. */
export function moveFocus(ids: string[], focusedId: string | null, delta: 1 | -1): string | null {
  if (ids.length === 0) return null;
  const index = focusedId === null ? -1 : ids.indexOf(focusedId);
  if (index < 0) return ids[0];
  return ids[Math.min(Math.max(index + delta, 0), ids.length - 1)];
}

/**
 * Keeps keyboard focus sensible when the loaded rows change. A row that left
 * the list (approved out of the Suggested tab, for example) hands focus to the
 * row now at the same position. An empty list is a reload in progress, so the
 * focus is kept until rows come back.
 */
export function refocusAfterChange(
  ids: string[],
  focusedId: string | null,
  lastIndex: number
): { focusedId: string | null; index: number } {
  if (focusedId === null || ids.length === 0) return { focusedId, index: lastIndex };
  const index = ids.indexOf(focusedId);
  if (index >= 0) return { focusedId, index };
  const fallback = Math.min(Math.max(lastIndex, 0), ids.length - 1);
  return { focusedId: ids[fallback], index: fallback };
}

const STATUS_WORDS: Record<string, string> = {
  MATCHED: "matched",
  SUGGESTED: "suggested match",
  CONFLICT: "conflict",
  EXCEPTION: "exception",
  PENDING_SETTLEMENT_DATA: "pending settlement data",
};

/**
 * What a screen reader hears when J/K moves the focused row. The row itself
 * does not take DOM focus (that would pull focus out of whatever the user has
 * open), so the dashboard reads this out through a polite live region.
 */
export function focusAnnouncement(
  record: { bank_utr?: string | null; bank_amount?: string; match_status?: string },
  position: number,
  total: number
): string {
  const status = STATUS_WORDS[record.match_status ?? ""] ?? (record.match_status ?? "").toLowerCase();
  const what = `Row ${position} of ${total}: ${record.bank_utr || "no UTR"}, ${record.bank_amount ?? ""}, ${status}.`;
  return canReview(record) ? `${what} Press A to approve or D to deny.` : what;
}

/** Only rows waiting on a CA decision can be approved or denied from the keyboard. */
export function canReview(record: { match_status?: string } | undefined): boolean {
  return record?.match_status === "SUGGESTED";
}

/**
 * How far to scroll so an item spanning [top, bottom] sits inside the visible
 * band [viewTop, viewBottom]. 0 when it is already visible; an item taller than
 * the band is aligned to its top.
 */
export function revealDelta(top: number, bottom: number, viewTop: number, viewBottom: number): number {
  if (top < viewTop || bottom - top > viewBottom - viewTop) return top - viewTop;
  if (bottom > viewBottom) return bottom - viewBottom;
  return 0;
}
