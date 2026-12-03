/**
 * useStockIndex Hook
 *
 * Manage stock index loading and state
 */

import { useState, useEffect } from 'react';
import type { StockIndexItem } from '../types/stockIndex';
import { loadStockIndex } from '../utils/stockIndexLoader';
import type { IndexLoadResult } from '../utils/stockIndexLoader';

// The registry is static within the current hour (the loader URL already uses
// an hourly cache-buster). Sharing one resolved result across hook instances
// avoids re-downloading and re-parsing the 3.2 MB index every time the user
// navigates away from and back to the dashboard. Failures are not cached, so
// a later mount can still retry.
let cachedResult: IndexLoadResult | null = null;
let cachedHour = -1;
let inFlight: Promise<IndexLoadResult> | null = null;

function getStockIndexResult(): Promise<IndexLoadResult> {
  const hour = Math.floor(Date.now() / 3600000);
  if (cachedResult && cachedHour === hour) {
    return Promise.resolve(cachedResult);
  }
  if (inFlight) {
    return inFlight;
  }
  inFlight = loadStockIndex().then(
    (result) => {
      if (result.loaded) {
        cachedResult = result;
        cachedHour = hour;
      }
      inFlight = null;
      return result;
    },
    (error: unknown) => {
      inFlight = null;
      throw error;
    },
  );
  return inFlight;
}

export interface UseStockIndexResult {
  /** Stock index data */
  index: StockIndexItem[];
  /** Is loading */
  loading: boolean;
  /** Load error */
  error: Error | null;
  /** Whether fallback mode is used */
  fallback: boolean;
  /** Is loaded */
  loaded: boolean;
}

/**
 * Stock index loading Hook
 *
 * @returns Index state and data
 */
export function useStockIndex(enabled = true): UseStockIndexResult {
  const [index, setIndex] = useState<StockIndexItem[]>([]);
  const [loading, setLoading] = useState(enabled);
  const [error, setError] = useState<Error | null>(null);
  const [fallback, setFallback] = useState(false);

  useEffect(() => {
    if (!enabled) {
      return;
    }

    let mounted = true;

    async function load() {
      setLoading(true);
      setError(null);

      const result: IndexLoadResult = await getStockIndexResult();

      if (mounted) {
        setIndex(result.data);
        setFallback(result.fallback);
        if (result.error) {
          setError(result.error);
        }
        setLoading(false);
      }
    }

    load();

    return () => {
      mounted = false;
    };
  }, [enabled]);

  return {
    index: enabled ? index : [],
    loading: enabled ? loading : false,
    error: enabled ? error : null,
    fallback: enabled ? fallback : false,  // Whether fallback
    loaded: enabled ? !loading : false,
  };
}

/**
 * Get default exported Hook
 */
export default useStockIndex;
