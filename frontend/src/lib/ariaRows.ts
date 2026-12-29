// ARIA row indices for the reconciliation ledger table.
//
// The table is a grid: the header row is row 1, so the first record row is
// row 2. An expanded record renders a detail row directly under it, which
// pushes every later record down by one. Both helpers take `expandedIndex`,
// the position of the expanded record in the loaded list, or -1 when no
// record is expanded.

/** `aria-rowindex` for the record at `index`. */
export function rowIndexFor(index: number, expandedIndex: number): number {
  return index + 2 + (expandedIndex >= 0 && index > expandedIndex ? 1 : 0);
}

/**
 * `aria-rowcount` for the table: the header, one row per loaded record, and
 * one more for the expanded detail row. -1 means the count is not known
 * because another page of records can still load.
 */
export function rowCountFor(
  loadedCount: number,
  hasMore: boolean,
  expandedIndex: number,
): number {
  if (hasMore) return -1;
  return loadedCount + 1 + (expandedIndex >= 0 ? 1 : 0);
}
