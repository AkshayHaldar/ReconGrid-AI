import { useEffect, useState } from "react";
import { fetchWaterfall } from "./api";
import { FeeWaterfall } from "./types";

interface Loaded {
  batchId: string;
  waterfall: FeeWaterfall | null;
  failed: boolean;
}

/**
 * Server-computed waterfall of a batch. Fetched again whenever `refreshKey` changes (null waits).
 * The previous figures of the same batch stay on screen while a refresh is in flight.
 */
export function useFeeWaterfall(batchId: string, refreshKey: object | null) {
  const [loaded, setLoaded] = useState<Loaded>({ batchId, waterfall: null, failed: false });
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    if (!refreshKey) return;
    let cancelled = false;
    fetchWaterfall(batchId)
      .then((waterfall) => {
        if (!cancelled) setLoaded({ batchId, waterfall, failed: false });
      })
      .catch(() => {
        // Old totals could now be wrong, so show the failure instead of them.
        if (!cancelled) setLoaded({ batchId, waterfall: null, failed: true });
      });
    return () => {
      cancelled = true;
    };
  }, [batchId, refreshKey, attempt]);

  const isCurrent = loaded.batchId === batchId;
  return {
    waterfall: isCurrent ? loaded.waterfall : null,
    failed: isCurrent && loaded.failed,
    retry: () => setAttempt((n) => n + 1),
  };
}
