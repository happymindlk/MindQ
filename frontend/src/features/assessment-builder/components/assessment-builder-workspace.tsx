import { useCallback, useMemo, useState } from 'react';
import { useSearchParams } from 'react-router-dom';
import { AlertTriangle } from 'lucide-react';
import { useBuilderToast } from '../hooks/use-builder-toast';
import type { ModuleLibraryState } from '../hooks/use-module-library';
import type { AssessmentModule, ModuleCreateInput } from '../types/module';
import { ArchiveDialog } from './archive-dialog';
import { CreateModuleDialog } from './create-module-dialog';
import type { CreateModuleDraft } from './create-module-dialog';
import { ModuleEditorDrawer } from './module-editor-drawer';
import { ModuleLibraryHub } from './module-library-hub';
import type { HubFilter } from './module-library-hub';
import { NeonButton } from './primitives';
import { friendlyErrorMessage } from '../../../lib/friendly-error';

const ASSESSMENT_ID_PARAM = 'assessmentId';

interface AssessmentBuilderWorkspaceProps {
  library: ModuleLibraryState;
  filter: HubFilter;
  search: string;
  onClearSearch?: () => void;
  createDraft: CreateModuleDraft | null;
  onCreateDraftChange: (draft: CreateModuleDraft | null) => void;
}

/**
 * Library hub + module editor drawer + lifecycle dialogs. The host page owns
 * the header, search, and tabs, and passes the shared library state in.
 *
 * Open drawer identity is synced to ``?assessmentId=`` so tab blur / minimize /
 * hard refresh restores the same panel.
 */
export function AssessmentBuilderWorkspace({
  library,
  filter,
  search,
  onClearSearch,
  createDraft,
  onCreateDraftChange,
}: AssessmentBuilderWorkspaceProps) {
  const { toast } = useBuilderToast();
  const { modules, loading, error, refresh, createModule, archiveModule, upsertLocal } = library;
  const [searchParams, setSearchParams] = useSearchParams();
  const openId = searchParams.get(ASSESSMENT_ID_PARAM);
  const [archiveId, setArchiveId] = useState<string | null>(null);
  const [archiving, setArchiving] = useState(false);
  const [creating, setCreating] = useState(false);
  const [createKey, setCreateKey] = useState(0);

  const setOpenId = useCallback(
    (id: string | null) => {
      setSearchParams(
        (prev) => {
          const next = new URLSearchParams(prev);
          if (id) next.set(ASSESSMENT_ID_PARAM, id);
          else next.delete(ASSESSMENT_ID_PARAM);
          return next;
        },
        { replace: true },
      );
    },
    [setSearchParams],
  );

  const archiveTarget = useMemo<AssessmentModule | null>(
    () => modules.find((m) => m.id === archiveId) ?? null,
    [archiveId, modules],
  );

  const onCreate = useCallback(
    async (input: ModuleCreateInput) => {
      setCreating(true);
      try {
        const created = await createModule(input);
        onCreateDraftChange(null);
        toast({
          title: `"${created.title}" saved as draft v${created.version}`,
          variant: 'success',
        });
        setOpenId(created.id);
      } catch (err) {
        toast({ title: friendlyErrorMessage(err, 'Could not create this module.'), variant: 'error' });
      } finally {
        setCreating(false);
      }
    },
    [createModule, onCreateDraftChange, setOpenId, toast],
  );

  const onArchive = useCallback(async () => {
    if (!archiveTarget) return;
    setArchiving(true);
    try {
      await archiveModule(archiveTarget.id);
      toast({
        title: `Deleted "${archiveTarget.title}" v${archiveTarget.version}`,
        description: 'Historical responses remain intact.',
        variant: 'success',
      });
      if (openId === archiveTarget.id) setOpenId(null);
      setArchiveId(null);
    } catch (err) {
      toast({ title: friendlyErrorMessage(err, 'Could not delete this assessment.'), variant: 'error' });
    } finally {
      setArchiving(false);
    }
  }, [archiveModule, archiveTarget, openId, setOpenId, toast]);

  const requestCreate = useCallback(
    (kind: CreateModuleDraft['kind'], category: CreateModuleDraft['category']) => {
      setCreateKey((k) => k + 1);
      onCreateDraftChange({ kind, category });
    },
    [onCreateDraftChange],
  );

  return (
    <div className="rounded-2xl border border-slate-200 bg-slate-50 p-4 text-slate-900 sm:p-6 dark:border-slate-800 dark:bg-slate-950 dark:text-slate-100">
      {error && (
        <div role="alert" className="mb-4 flex items-center justify-between gap-2 rounded-lg border border-rose-300 bg-rose-50 px-3 py-2 text-sm text-rose-700 dark:border-rose-500/40 dark:bg-rose-500/10 dark:text-rose-200">
          <span className="flex items-center gap-2">
            <AlertTriangle className="h-4 w-4" aria-hidden /> {error}
          </span>
          <NeonButton size="sm" variant="outline" onClick={() => void refresh()}>
            Retry
          </NeonButton>
        </div>
      )}

      <ModuleLibraryHub
        modules={modules}
        filter={filter}
        search={search}
        onClearSearch={onClearSearch}
        activeId={openId}
        loading={loading}
        onOpen={setOpenId}
        onArchive={setArchiveId}
        onCreate={requestCreate}
      />

      <ModuleEditorDrawer
        moduleId={openId}
        onClose={() => setOpenId(null)}
        onModuleChanged={upsertLocal}
        onOpenModule={setOpenId}
        onRequestArchive={setArchiveId}
      />

      <ArchiveDialog
        key={archiveId ?? 'none'}
        module={archiveTarget}
        open={archiveTarget !== null}
        onOpenChange={(open) => !open && !archiving && setArchiveId(null)}
        onConfirm={() => void onArchive()}
        archiving={archiving}
      />

      <CreateModuleDialog
        key={createDraft ? `${createKey}-${createDraft.kind}-${createDraft.category ?? ''}` : 'closed'}
        draft={createDraft}
        onOpenChange={(open) => !open && !creating && onCreateDraftChange(null)}
        onCreate={onCreate}
        creating={creating}
      />
    </div>
  );
}
