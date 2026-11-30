import { Trash2 } from 'lucide-react';
import { NeonButton, NeonDialog } from './primitives';

export interface RemoveQuestionTarget {
  id: string;
  /** 1-based display position in the question list. */
  position: number;
  prompt: string;
}

interface RemoveQuestionDialogProps {
  target: RemoveQuestionTarget | null;
  onOpenChange: (open: boolean) => void;
  onConfirm: () => void;
  removing: boolean;
}

const PREVIEW_CHARS = 120;

export function RemoveQuestionDialog({ target, onOpenChange, onConfirm, removing }: RemoveQuestionDialogProps) {
  if (!target) return null;
  const prompt = target.prompt.trim();
  const preview = prompt.length > PREVIEW_CHARS ? `${prompt.slice(0, PREVIEW_CHARS)}…` : prompt;

  return (
    <NeonDialog
      open
      onOpenChange={onOpenChange}
      tone="danger"
      title={`Remove question ${target.position}?`}
      description="The question is removed from this draft right away."
      footer={
        <>
          <NeonButton variant="ghost" onClick={() => onOpenChange(false)} disabled={removing}>
            Cancel
          </NeonButton>
          <NeonButton variant="danger" onClick={onConfirm} loading={removing}>
            <Trash2 className="h-4 w-4" aria-hidden />
            Remove question
          </NeonButton>
        </>
      }
    >
      <div className="space-y-3 text-sm">
        {preview && (
          <p className="break-words rounded-lg border border-border bg-surface-raised px-3 py-2 text-foreground">
            {preview}
          </p>
        )}
        <p className="text-muted">
          Its answer key and any attached media go with it. Re-create the question if you need it back.
        </p>
      </div>
    </NeonDialog>
  );
}
