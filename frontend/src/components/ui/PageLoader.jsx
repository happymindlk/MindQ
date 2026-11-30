import React from 'react';
import Skeleton from './Skeleton';

/**
 * Full-screen boot skeleton shown while auth / session state resolves.
 * Mirrors the app shell (top bar + page header + content rows) so the first
 * paint matches the layout that replaces it, instead of bare "Loading..." text.
 */
export default function PageLoader({ label = 'Loading' }) {
  return (
    <div className="min-h-screen bg-canvas flex flex-col" role="status" aria-label={label} aria-busy="true">
      <div className="h-12 flex items-center justify-between px-4 border-b border-border bg-surface">
        <Skeleton className="h-5 w-24" />
        <Skeleton className="h-7 w-7 rounded-full" />
      </div>
      <div className="flex-1 w-full max-w-5xl mx-auto px-4 py-8 space-y-6">
        <div className="space-y-2">
          <Skeleton className="h-6 w-48" />
          <Skeleton className="h-3 w-72 max-w-full" />
        </div>
        <div className="rounded-lg border border-border bg-surface divide-y divide-border">
          {[0, 1, 2, 3].map((i) => (
            <div key={i} className="flex items-center gap-3 px-3 py-3">
              <Skeleton className="h-4 flex-1" />
              <Skeleton className="h-4 w-16" />
              <Skeleton className="h-4 w-12" />
            </div>
          ))}
        </div>
      </div>
      <span className="sr-only">{label}…</span>
    </div>
  );
}
