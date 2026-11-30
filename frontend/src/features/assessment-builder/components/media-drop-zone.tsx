import { useCallback, useId, useRef, useState } from 'react';
import type { DragEvent, KeyboardEvent } from 'react';
import { AlertTriangle, ImagePlus, Loader2, RefreshCw, Trash2, Undo2, X } from 'lucide-react';
import { ALLOWED_MEDIA_TYPES, MAX_MEDIA_BYTES } from '../api/media-upload';
import type { StorageClient } from '../api/media-upload';
import { friendlyErrorMessage } from '../../../lib/friendly-error';
import { useMediaUpload } from '../hooks/use-media-upload';

interface MediaDropZoneProps {
  moduleId: string;
  value: string | null;
  onChange: (url: string | null) => void;
  disabled?: boolean;
  storage?: StorageClient;
}

const ACCEPT = Object.keys(ALLOWED_MEDIA_TYPES).join(',');

export function MediaDropZone({ moduleId, value, onChange, disabled = false, storage }: MediaDropZoneProps) {
  const { phase, upload, cancel, reset } = useMediaUpload(moduleId, storage);
  const [dragOver, setDragOver] = useState(false);
  const inputRef = useRef<HTMLInputElement>(null);
  const lastFileRef = useRef<File | null>(null);
  // Last removed URL, kept so an accidental remove can be undone until a new file replaces it.
  const [removedUrl, setRemovedUrl] = useState<string | null>(null);
  const hintId = useId();

  const handleFile = useCallback(
    async (file: File | undefined) => {
      if (!file || disabled) return;
      setRemovedUrl(null);
      lastFileRef.current = file;
      const result = await upload(file);
      if (result) onChange(result.publicUrl);
    },
    [disabled, onChange, upload],
  );

  const onDrop = (e: DragEvent<HTMLDivElement>) => {
    e.preventDefault();
    setDragOver(false);
    void handleFile(e.dataTransfer.files[0]);
  };

  const openPicker = () => {
    if (!disabled && phase.status !== 'uploading') inputRef.current?.click();
  };

  const onKeyDown = (e: KeyboardEvent<HTMLDivElement>) => {
    if (e.key === 'Enter' || e.key === ' ') {
      e.preventDefault();
      openPicker();
    }
  };

  const uploading = phase.status === 'uploading';

  return (
    <div className="space-y-2">
      <span className="block text-[11px] font-semibold uppercase tracking-wider text-muted">
        Media asset <span className="font-normal normal-case tracking-normal text-muted">(optional)</span>
      </span>

      {value ? (
        <figure className="relative overflow-hidden rounded-xl border border-border bg-surface-raised">
          <img src={value} alt="Question media preview" className="max-h-64 w-full object-contain" loading="lazy" />
          <figcaption className="flex items-center justify-between gap-2 border-t border-border px-3 py-2">
            <span className="truncate font-mono text-[11px] text-muted" title={value}>
              {value.split('/').pop()}
            </span>
            {!disabled && (
              <span className="flex gap-1">
                <button
                  type="button"
                  onClick={openPicker}
                  className="rounded px-2 py-1 text-[11px] font-semibold text-primary-text hover:bg-surface focus:outline-none focus-visible:ring-2 focus-visible:ring-primary"
                >
                  Replace
                </button>
                <button
                  type="button"
                  onClick={() => {
                    setRemovedUrl(value);
                    onChange(null);
                    reset();
                  }}
                  aria-label="Remove media"
                  className="rounded p-1 text-muted hover:bg-surface hover:text-danger focus:outline-none focus-visible:ring-2 focus-visible:ring-danger"
                >
                  <Trash2 className="h-3.5 w-3.5" />
                </button>
              </span>
            )}
          </figcaption>
        </figure>
      ) : (
        <>
        {removedUrl && !disabled && !uploading && (
          <div
            role="status"
            className="flex items-center justify-between gap-2 rounded-lg border border-border bg-surface-raised px-3 py-2 text-xs text-muted"
          >
            <span className="min-w-0 truncate" title={removedUrl}>
              Media removed: <span className="font-mono">{removedUrl.split('/').pop()}</span>
            </span>
            <button
              type="button"
              onClick={() => {
                onChange(removedUrl);
                setRemovedUrl(null);
              }}
              className="inline-flex shrink-0 items-center gap-1 rounded px-2 py-1 font-semibold text-primary-text hover:bg-surface focus:outline-none focus-visible:ring-2 focus-visible:ring-primary"
            >
              <Undo2 className="h-3 w-3" aria-hidden /> Undo
            </button>
          </div>
        )}
        <div
          role="button"
          tabIndex={disabled ? -1 : 0}
          aria-disabled={disabled || uploading}
          aria-describedby={hintId}
          onClick={openPicker}
          onKeyDown={onKeyDown}
          onDragOver={(e) => {
            e.preventDefault();
            if (!disabled) setDragOver(true);
          }}
          onDragLeave={() => setDragOver(false)}
          onDrop={onDrop}
          className={`flex min-h-32 cursor-pointer flex-col items-center justify-center gap-2 rounded-xl border-2 border-dashed px-4 py-6 text-center transition-all focus:outline-none focus-visible:ring-2 focus-visible:ring-primary ${
            dragOver
              ? 'border-primary bg-primary/10'
              : 'border-border bg-surface-raised hover:border-primary/50'
          } ${disabled ? 'cursor-not-allowed opacity-50' : ''}`}
        >
          {uploading ? (
            <>
              <Loader2 className="h-6 w-6 animate-spin text-primary-text" aria-hidden />
              <p className="text-sm text-foreground" aria-live="polite">
                Uploading {phase.fileName}…
              </p>
              <button
                type="button"
                onClick={(e) => {
                  e.stopPropagation();
                  cancel();
                }}
                className="inline-flex items-center gap-1 text-xs font-semibold text-muted hover:text-danger"
              >
                <X className="h-3 w-3" aria-hidden /> Cancel
              </button>
            </>
          ) : (
            <>
              <ImagePlus className="h-6 w-6 text-muted" aria-hidden />
              <p className="text-sm text-foreground">
                Drop a matrix, chart, or diagram here, or <span className="font-semibold text-primary-text">browse</span>
              </p>
              <p id={hintId} className="text-[11px] text-muted">
                PNG, JPEG, or WebP · max {Math.round(MAX_MEDIA_BYTES / (1024 * 1024))} MB · stored in assessment-media
              </p>
            </>
          )}
        </div>
        </>
      )}

      {phase.status === 'error' && (
        <div
          role="alert"
          className="flex items-start justify-between gap-2 rounded-lg border border-rose-500/40 bg-rose-500/10 px-3 py-2 text-xs text-rose-200"
        >
          <span className="flex items-start gap-2">
            <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" aria-hidden />
            {friendlyErrorMessage(phase.error, 'Upload failed. Try again.')}
          </span>
          {lastFileRef.current && (phase.error.code === 'network' || phase.error.code === 'unknown' || phase.error.code === 'aborted') && (
            <button
              type="button"
              onClick={() => void handleFile(lastFileRef.current ?? undefined)}
              className="inline-flex shrink-0 items-center gap-1 font-semibold text-rose-100 hover:text-white"
            >
              <RefreshCw className="h-3 w-3" aria-hidden /> Retry
            </button>
          )}
        </div>
      )}

      <input
        ref={inputRef}
        type="file"
        accept={ACCEPT}
        className="sr-only"
        tabIndex={-1}
        aria-hidden
        onChange={(e) => {
          void handleFile(e.target.files?.[0]);
          e.target.value = '';
        }}
      />
    </div>
  );
}
