import React, { Suspense, useLayoutEffect, useRef, useState } from 'react';
import { useLocation, useOutlet } from 'react-router-dom';
import { ADMIN_KEEP_PATTERNS, resolveKeepAliveKey } from './keep-alive-routes';
import Skeleton from './ui/Skeleton';

/** In-shell placeholder while a lazily loaded page chunk downloads. */
function RouteChunkFallback() {
  return (
    <div className="w-full space-y-4 py-2" role="status" aria-label="Loading" aria-busy="true">
      <Skeleton className="h-6 w-48" />
      <Skeleton className="h-3 w-72 max-w-full" />
      <Skeleton className="h-40 w-full" />
    </div>
  );
}

/**
 * Preserve visited tab trees with CSS hide/show so switching back is instant.
 *
 * @param {{ patterns?: { key: string, path: string, end: boolean }[] }} [props]
 */
export default function KeepAliveOutlet({ patterns = ADMIN_KEEP_PATTERNS }) {
  const outlet = useOutlet();
  const { pathname } = useLocation();
  const keepKey = resolveKeepAliveKey(pathname, patterns);
  const cacheRef = useRef(new Map());
  const [, setVersion] = useState(0);

  useLayoutEffect(() => {
    if (keepKey == null || outlet == null) return;
    // Freeze the first mounted tree for this key; later visits reuse it so
    // local UI state survives while useParams/useLocation still update.
    if (!cacheRef.current.has(keepKey)) {
      cacheRef.current.set(keepKey, outlet);
      setVersion((v) => v + 1);
    }
  }, [keepKey, outlet]);

  const cached = keepKey != null ? cacheRef.current.get(keepKey) : null;

  return (
    <>
      {[...cacheRef.current.entries()].map(([key, node]) => {
        const active = key === keepKey;
        return (
          <div
            key={key}
            hidden={!active}
            style={{ display: active ? 'contents' : 'none' }}
            aria-hidden={active ? undefined : true}
          >
            {/* One boundary per tree: a chunk loading for one tab never blanks another. */}
            <Suspense fallback={<RouteChunkFallback />}>{node}</Suspense>
          </div>
        );
      })}
      {keepKey == null || !cached ? (
        <Suspense fallback={<RouteChunkFallback />}>{outlet}</Suspense>
      ) : null}
    </>
  );
}
