import { useCallback, useEffect, useState } from "react";

type Result<T> = { fn: unknown; nonce: number; data: T | null; error: string | null };

/**
 * Loads data with `fn` and re-loads when `fn`'s identity changes (wrap it in
 * `useCallback` with the real inputs) or `reload()` is called.
 *
 * `loading` is *derived* ("the stored result belongs to a different request"),
 * so no state is set synchronously inside the effect -- it is only set from
 * the async callbacks. This is the React-recommended shape and satisfies
 * `react-hooks/set-state-in-effect`. While loading, `data` and `error` are
 * null. Pass `enabled=false` to skip loading entirely (loading stays false).
 */
export function useAsyncLoad<T>(fn: () => Promise<T>, fallbackError: string, enabled = true) {
  const [nonce, setNonce] = useState(0);
  const [res, setRes] = useState<Result<T> | null>(null);

  useEffect(() => {
    if (!enabled) return;
    let cancelled = false;
    fn()
      .then((data) => {
        if (!cancelled) setRes({ fn, nonce, data, error: null });
      })
      .catch((e: unknown) => {
        if (!cancelled)
          setRes({ fn, nonce, data: null, error: e instanceof Error ? e.message : fallbackError });
      });
    return () => {
      cancelled = true;
    };
  }, [fn, nonce, enabled, fallbackError]);

  const loading = enabled && (res === null || res.fn !== fn || res.nonce !== nonce);
  const reload = useCallback(() => setNonce((n) => n + 1), []);
  return {
    data: loading || !res ? null : res.data,
    error: loading || !res ? null : res.error,
    loading,
    reload,
  };
}
