import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useNavigate, useParams, useSearchParams } from 'react-router-dom';
import { Check, ChevronDown, Eye, FileText, GripVertical, Plus, Save, Search, Trash2, Upload, X } from 'lucide-react';
import Button from '../../components/ui/Button';
import Input from '../../components/ui/Input';
import Badge from '../../components/ui/Badge';
import Modal from '../../components/ui/Modal';
import { useToast } from '../../components/ui/useToast';
import { adminApi } from '../../lib/adminApi';
import { friendlyErrorMessage } from '../../lib/friendly-error';
import { cachedQuery } from '../../lib/query-cache';
import {
  ComposerDndProvider,
  ComposerLibraryPane,
  ComposerSequence,
} from '../../features/assessment-builder/components/package-composer';
import { LivePreviewDrawer } from '../../features/assessment-builder/components/live-preview-drawer';
import { catalogFromRow } from '../../features/assessment-builder/lib/catalog';
import {
  fromSriLankaInputValue,
  toSriLankaInputValue,
} from '../../features/package-schedule/sri-lanka-time';
import { scheduleWindowError } from '../../features/package-schedule/schedule-window';
import {
  hasRoleBriefTemplate,
  insertRoleBriefTemplate,
} from '../../features/suite-builder/role-brief-template';
import {
  createDraftIdGate,
  createDraftSaveController,
  createPendingWriteTracker,
  isAbortError,
  isPackageLockedError,
  isPackageSaveAllowed,
} from '../../features/suite-builder/package-draft-autosave';
import {
  clearSuiteDraft,
  migrateSuiteDraft,
  readSuiteDraft,
  suiteDraftHasContent,
  writeSuiteDraft,
} from '../../features/suite-builder/suite-draft-cache';
import { CORPORATES_QUERY_KEY } from './corporates/use-corporates';
import { DEFAULT_REPORT_PLAN, REPORT_PLAN_OPTIONS, normalizeReportPlan } from '../../lib/report-plan';

/** Distinct from `admin:library-modules` — Suite Builder hits `/packages/modules`. */
const PACKAGE_MODULES_QUERY_KEY = 'admin:package-modules';

function moduleMinutes(mod) {
  const seconds = Number(mod.duration_seconds) || Number(mod.time_limit_minutes) * 60 || 0;
  return seconds > 0 ? Math.round(seconds / 60) : null;
}

const fieldClass =
  'w-full rounded-md bg-white dark:bg-slate-950 border border-slate-200 dark:border-slate-800 text-foreground text-sm px-3 py-2 focus:outline-none focus-visible:ring-2 focus-visible:ring-primary/50 focus-visible:border-primary placeholder:text-muted/70';

function emptyCustom() {
  return {
    prompt: '',
    question_type: 'mcq',
    options: ['', '', '', ''],
    correct_answer_or_rubric: '',
    evaluated_competency: 'Technical',
    weight: 3,
  };
}


function CompanySelect({ corporates, value, disabled, onChange }) {
  const [open, setOpen] = useState(false);
  const wrapRef = useRef(null);
  const selected = corporates.find((c) => c.id === value);

  useEffect(() => {
    if (!open) return undefined;
    const onDoc = (event) => {
      if (wrapRef.current && !wrapRef.current.contains(event.target)) {
        setOpen(false);
      }
    };
    document.addEventListener('mousedown', onDoc);
    return () => document.removeEventListener('mousedown', onDoc);
  }, [open]);

  return (
    <div ref={wrapRef} className="relative">
      <button
        type="button"
        id="company"
        disabled={disabled}
        aria-haspopup="listbox"
        aria-expanded={open}
        aria-describedby="company-help"
        onClick={() => setOpen((prev) => !prev)}
        className={`${fieldClass} h-9 flex items-center justify-between gap-2 text-left disabled:opacity-50`}
      >
        <span className={selected ? 'truncate' : 'text-muted/70 truncate'}>
          {selected ? selected.name : 'Select company'}
        </span>
        <ChevronDown className="w-3.5 h-3.5 text-slate-400 dark:text-slate-500 shrink-0" aria-hidden />
      </button>
      {open && !disabled && (
        <ul
          role="listbox"
          className="absolute z-20 mt-1 w-full max-h-64 overflow-y-auto rounded-md border border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900 py-1 shadow-lg"
        >
          {corporates.length === 0 ? (
            <li className="px-3 py-2 text-sm text-slate-400 dark:text-slate-500">No clients yet</li>
          ) : (
            corporates.map((c) => (
              <li key={c.id}>
                <button
                  type="button"
                  role="option"
                  aria-selected={c.id === value}
                  className={`w-full text-left px-3 py-2 text-sm text-slate-900 dark:text-slate-100 hover:bg-slate-100 dark:hover:bg-slate-800 ${
                    c.id === value ? 'bg-indigo-50 text-indigo-700 dark:bg-indigo-950/40 dark:text-indigo-300' : ''
                  }`}
                  onClick={() => {
                    onChange(c.id);
                    setOpen(false);
                  }}
                  title={c.name}
                >
                  <span className="block truncate">{c.name}</span>
                </button>
              </li>
            ))
          )}
        </ul>
      )}
    </div>
  );
}

const MODULE_EDIT_FLUSH_MS = 120;

function ModuleChip({ mod, questions, editable, onRemove, onQuestionsChange, dragHandle }) {
  const [open, setOpen] = useState(false);
  const propsItems = Array.isArray(questions) ? questions : [];
  // Local draft so keystrokes do not re-render the entire suite tree.
  const [localItems, setLocalItems] = useState(propsItems);
  const localRef = useRef(localItems);
  const flushTimerRef = useRef(null);
  const propsSig = `${mod.id}:${propsItems.length}:${propsItems.map((q) => q.id).join(',')}`;

  useEffect(() => {
    setLocalItems(propsItems);
    localRef.current = propsItems;
  }, [propsSig]);

  useEffect(
    () => () => {
      if (flushTimerRef.current != null) window.clearTimeout(flushTimerRef.current);
    },
    [],
  );

  const flushToParent = useCallback(() => {
    if (!onQuestionsChange) return;
    onQuestionsChange(mod.id, localRef.current);
  }, [mod.id, onQuestionsChange]);

  const scheduleFlush = useCallback(() => {
    if (!onQuestionsChange) return;
    if (flushTimerRef.current != null) window.clearTimeout(flushTimerRef.current);
    flushTimerRef.current = window.setTimeout(() => {
      flushTimerRef.current = null;
      flushToParent();
    }, MODULE_EDIT_FLUSH_MS);
  }, [flushToParent, onQuestionsChange]);

  const updateLocal = useCallback(
    (next) => {
      localRef.current = next;
      setLocalItems(next);
      scheduleFlush();
    },
    [scheduleFlush],
  );

  const items = localItems;
  const canExpand = items.length > 0;

  return (
    <div className="rounded-md border border-slate-200 dark:border-slate-800 bg-surface-raised overflow-hidden">
      <div className="flex items-start gap-2 px-2.5 py-2">
        {dragHandle ?? (
          <GripVertical className="w-3.5 h-3.5 text-slate-400 dark:text-slate-500 mt-0.5 shrink-0" aria-hidden />
        )}
        <div className="min-w-0 flex-1">
          <p className="text-sm font-medium text-foreground truncate">{mod.title}</p>
          <p className="text-2xs uppercase tracking-wider text-slate-500 dark:text-slate-400 mt-0.5 tabular-data">
            {mod.module_kind} · {items.length || mod.question_count || 0} items
            {moduleMinutes(mod) != null && ` · ${moduleMinutes(mod)} min`}
            {mod.version > 1 && ` · v${mod.version}`}
          </p>
          {mod.upgraded_from_version != null && (
            <p className="mt-1 text-2xs text-indigo-600 dark:text-indigo-300">
              Updated from v{mod.upgraded_from_version} to the latest published version
            </p>
          )}
        </div>
        {canExpand && (
          <button
            type="button"
            onClick={() => setOpen((v) => !v)}
            className="p-1 rounded text-slate-500 dark:text-slate-400 hover:text-slate-900 dark:hover:text-slate-100"
            aria-expanded={open}
            aria-label={open ? 'Collapse questions' : 'Expand questions'}
          >
            <ChevronDown
              className={`w-3.5 h-3.5 transition-transform ${open ? 'rotate-0' : '-rotate-90'}`}
            />
          </button>
        )}
        {onRemove && (
          <button
            type="button"
            onClick={() => onRemove(mod.id)}
            className="p-1 rounded text-slate-500 dark:text-slate-400 hover:text-danger"
            aria-label={`Remove ${mod.title}`}
          >
            <X className="w-3.5 h-3.5" />
          </button>
        )}
      </div>
      {open && (
        <ul className="border-t border-slate-200 dark:border-slate-800 divide-y divide-slate-200 dark:divide-slate-800 bg-surface">
          {items.map((q, index) => {
            const prompt = q.prompt || q.text || '';
            const qtype = q.type || q.question_type || 'likert';
            return (
              <li key={q.id || index} className="px-2.5 py-2 space-y-1.5">
                <div className="flex items-center gap-2">
                  <span className="text-2xs font-mono text-slate-400 dark:text-slate-500">
                    {String(index + 1).padStart(2, '0')}
                  </span>
                  <span className="text-2xs uppercase tracking-wider text-slate-400 dark:text-slate-500">
                    {qtype}
                  </span>
                </div>
                <textarea
                  rows={2}
                  disabled={!editable}
                  className={`${fieldClass} resize-y min-h-10 text-xs`}
                  value={prompt}
                  onChange={(e) => {
                    const next = items.map((row, i) => {
                      if (i !== index) return row;
                      const updated = { ...row };
                      if ('prompt' in updated || !('text' in updated)) {
                        updated.prompt = e.target.value;
                      } else {
                        updated.text = e.target.value;
                      }
                      return updated;
                    });
                    updateLocal(next);
                  }}
                  onBlur={flushToParent}
                />
                {Array.isArray(q.options) && q.options.length > 0 && (
                  <div className="grid grid-cols-1 gap-1">
                    {q.options.map((opt, oi) => (
                      <input
                        key={oi}
                        disabled={!editable}
                        className={`${fieldClass} h-7 text-xs`}
                        value={opt ?? ''}
                        onChange={(e) => {
                          const next = items.map((row, i) => {
                            if (i !== index) return row;
                            const opts = [...(row.options || [])];
                            opts[oi] = e.target.value;
                            return { ...row, options: opts };
                          });
                          updateLocal(next);
                        }}
                        onBlur={flushToParent}
                      />
                    ))}
                  </div>
                )}
              </li>
            );
          })}
        </ul>
      )}
    </div>
  );
}

function applyCachedSuiteFields(draft, setters) {
  if (!draft) return;
  setters.setCorporateId(draft.corporateId || '');
  setters.setTitle(draft.title || '');
  setters.setDescription(draft.description || '');
  setters.setTargetRole(draft.targetRole || '');
  setters.setReportPlan(normalizeReportPlan(draft.reportPlan));
  setters.setOpenTime(draft.openTime || '');
  setters.setCloseTime(draft.closeTime || '');
  setters.setCartIds(Array.isArray(draft.cartIds) ? draft.cartIds : []);
  setters.setModuleOverrides(
    draft.moduleOverrides && typeof draft.moduleOverrides === 'object'
      ? draft.moduleOverrides
      : {},
  );
  setters.setCustomQuestions(Array.isArray(draft.customQuestions) ? draft.customQuestions : []);
}

export default function SuiteBuilder() {
  const { packageId: routePackageId } = useParams();
  const [searchParams] = useSearchParams();
  const navigate = useNavigate();
  const { toast } = useToast();
  const loadPackageId =
    routePackageId || searchParams.get('packageId') || searchParams.get('draftId');
  const [modules, setModules] = useState([]);
  const [corporates, setCorporates] = useState([]);
  const [search, setSearch] = useState('');
  // Seed from session draft for create *and* edit routes so create→edit remount
  // keeps in-progress fields until the API hydrate completes.
  const [corporateId, setCorporateId] = useState(
    () => readSuiteDraft(loadPackageId || null)?.corporateId || '',
  );
  const [title, setTitle] = useState(
    () => readSuiteDraft(loadPackageId || null)?.title || '',
  );
  const [description, setDescription] = useState(
    () => readSuiteDraft(loadPackageId || null)?.description || '',
  );
  const [targetRole, setTargetRole] = useState(
    () => readSuiteDraft(loadPackageId || null)?.targetRole || '',
  );
  const [reportPlan, setReportPlan] = useState(() =>
    normalizeReportPlan(readSuiteDraft(loadPackageId || null)?.reportPlan),
  );
  const [openTime, setOpenTime] = useState(
    () => readSuiteDraft(loadPackageId || null)?.openTime || '',
  );
  const [closeTime, setCloseTime] = useState(
    () => readSuiteDraft(loadPackageId || null)?.closeTime || '',
  );
  const [cartIds, setCartIds] = useState(() => {
    const draft = readSuiteDraft(loadPackageId || null);
    return Array.isArray(draft?.cartIds) ? draft.cartIds : [];
  });
  const [moduleOverrides, setModuleOverrides] = useState(() => {
    const draft = readSuiteDraft(loadPackageId || null);
    return draft?.moduleOverrides && typeof draft.moduleOverrides === 'object'
      ? draft.moduleOverrides
      : {};
  });
  const [customQuestions, setCustomQuestions] = useState(() => {
    const draft = readSuiteDraft(loadPackageId || null);
    return Array.isArray(draft?.customQuestions) ? draft.customQuestions : [];
  });
  const [packageId, setPackageId] = useState(loadPackageId || null);
  const [status, setStatus] = useState('draft');
  const [saveState, setSaveState] = useState('idle');
  const [publishError, setPublishError] = useState(null);
  const [isPublishing, setIsPublishing] = useState(false);
  const [isUpdating, setIsUpdating] = useState(false);
  const [share, setShare] = useState(null);
  const [previewOpen, setPreviewOpen] = useState(false);
  const [libraryPickId, setLibraryPickId] = useState('');
  const [syncTargetId, setSyncTargetId] = useState('');
  const [syncModal, setSyncModal] = useState(null);
  const [discardOpen, setDiscardOpen] = useState(false);
  const [removeCustomIndex, setRemoveCustomIndex] = useState(null);
  const [jdPdfBusy, setJdPdfBusy] = useState(false);
  const [jdPdfError, setJdPdfError] = useState(null);
  const [jdPdfDragOver, setJdPdfDragOver] = useState(false);
  const [jdOverwrite, setJdOverwrite] = useState(null);
  const jdPdfInputRef = useRef(null);
  const skipSave = useRef(true);
  const skipCacheWrite = useRef(true);
  const draftSave = useRef(createDraftSaveController());
  /** Retains the server draft id across concurrent autosaves (tab blur / debounce races). */
  const draftIdGate = useRef(createDraftIdGate(loadPackageId || null));
  /** Once true, the editor is leaving after publish — block any residual saves. */
  const publishLeaving = useRef(false);
  /** Set synchronously on Publish click; blocks new autosaves / add-template calls. */
  const publishInFlight = useRef(false);
  const pendingWrites = useRef(createPendingWriteTracker());
  const hydratedPackageIdRef = useRef(null);
  const formSnapshotRef = useRef({});

  useEffect(() => {
    let cancelled = false;
    const shouldHydratePackage =
      Boolean(loadPackageId) && hydratedPackageIdRef.current !== loadPackageId;

    (async () => {
      // Catalog, companies, and (when editing) package detail are independent —
      // fire together. cachedQuery dedupes Layout shell prefetch + StrictMode remounts.
      const [modResult, corpResult, pkgResult] = await Promise.allSettled([
        cachedQuery(PACKAGE_MODULES_QUERY_KEY, () => adminApi.listGlobalModules()),
        cachedQuery(CORPORATES_QUERY_KEY, () => adminApi.listCorporates()),
        shouldHydratePackage
          ? adminApi.getAdminPackage(loadPackageId)
          : Promise.resolve(null),
      ]);
      if (cancelled) return;

      if (modResult.status === 'fulfilled') {
        // Merge rather than replace: the package load may already have added
        // cart modules with package-specific fields, and either request can land first.
        setModules((prev) => {
          const map = new Map(prev.map((m) => [m.id, m]));
          modResult.value.forEach((row) => map.set(row.id, { ...map.get(row.id), ...row }));
          return Array.from(map.values());
        });
      } else {
        console.error(modResult.reason);
        toast({
          title: friendlyErrorMessage(modResult.reason, 'Could not load the assessment catalog.'),
          variant: 'error',
        });
      }

      if (corpResult.status === 'fulfilled') {
        setCorporates(corpResult.value);
      } else {
        console.error(corpResult.reason);
        toast({
          title: friendlyErrorMessage(corpResult.reason, 'Could not load companies.'),
          variant: 'error',
        });
      }

      if (!shouldHydratePackage) return;
      if (pkgResult.status !== 'fulfilled' || !pkgResult.value) {
        if (pkgResult.status === 'rejected') console.error(pkgResult.reason);
        return;
      }

      const pkg = pkgResult.value;
      skipSave.current = true;
      skipCacheWrite.current = true;
      setPackageId(pkg.id);
      setCorporateId(pkg.corporate_id);
      setTitle(pkg.title || '');
      setDescription(pkg.description || '');
      setTargetRole(pkg.target_role || '');
      setReportPlan(normalizeReportPlan(pkg.report_plan));
      setOpenTime(toSriLankaInputValue(pkg.open_time));
      setCloseTime(toSriLankaInputValue(pkg.close_time));
      setStatus(pkg.status);
      setCustomQuestions(pkg.custom_questions || []);
      setCartIds((pkg.modules || []).map((m) => m.module_id).filter(Boolean));
      const overrides = {};
      (pkg.modules || []).forEach((m) => {
        if (m.module_id && Array.isArray(m.questions) && m.questions.length > 0) {
          overrides[m.module_id] = m.questions;
        }
      });
      setModuleOverrides(overrides);
      setModules((prev) => {
        const map = new Map(prev.map((m) => [m.id, m]));
        (pkg.modules || []).forEach((m) => {
          if (!m.module_id) return;
          const existing = map.get(m.module_id) || {};
          map.set(m.module_id, {
            ...existing,
            id: m.module_id,
            slug: m.slug,
            title: m.title,
            description: m.description,
            module_kind: m.module_kind,
            time_limit_minutes: m.time_limit_minutes,
            duration_seconds: m.duration_seconds,
            timer_mode: m.timer_mode,
            version: m.version,
            upgraded_from_version: m.upgraded_from_version ?? null,
            question_count: m.question_count,
            is_active: m.is_active,
            questions: m.questions || existing.questions || [],
          });
        });
        return Array.from(map.values());
      });
      // Prefer newer session draft (e.g. work typed before company/title autosave).
      const sessionDraft = readSuiteDraft(loadPackageId);
      if (suiteDraftHasContent(sessionDraft) && pkg.status !== 'published') {
        applyCachedSuiteFields(sessionDraft, {
          setCorporateId,
          setTitle,
          setDescription,
          setTargetRole,
          setReportPlan,
          setOpenTime,
          setCloseTime,
          setCartIds,
          setModuleOverrides,
          setCustomQuestions,
        });
      }
      hydratedPackageIdRef.current = loadPackageId;
      const upgraded = (pkg.modules || []).filter((m) => m.upgraded_from_version != null);
      if (upgraded.length > 0 && pkg.status !== 'published') {
        // Persist the resolved versions so the draft no longer points at stale ones.
        skipSave.current = false;
        toast({
          title: `${upgraded.length} module${upgraded.length === 1 ? '' : 's'} updated to the latest published version`,
          variant: 'success',
        });
      }
      if (pkg.status === 'published') {
        setShare({
          access_code: pkg.access_code,
          review_path: pkg.review_token ? `/client/review/${pkg.review_token}` : null,
        });
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [loadPackageId, toast]);

  const moduleById = useMemo(() => {
    const map = new Map();
    modules.forEach((m) => map.set(m.id, m));
    return map;
  }, [modules]);

  const cart = useMemo(
    () => cartIds.map((id) => moduleById.get(id)).filter(Boolean),
    [cartIds, moduleById],
  );

  const filtered = useMemo(() => {
    const q = search.trim().toLowerCase();
    return modules.filter((m) => {
      if (!q) return true;
      return (
        m.title.toLowerCase().includes(q) ||
        (m.description || '').toLowerCase().includes(q) ||
        m.module_kind.toLowerCase().includes(q)
      );
    });
  }, [modules, search]);

  const catalog = useMemo(() => modules.map((m) => catalogFromRow(m)), [modules]);
  const catalogById = useMemo(() => new Map(catalog.map((m) => [m.id, m])), [catalog]);
  const technicalModules = useMemo(
    () => filtered.filter((m) => (m.module_kind || '').toLowerCase() !== 'psychometric'),
    [filtered],
  );

  const selectedIds = useMemo(() => new Set(cartIds), [cartIds]);

  const locked = !isPackageSaveAllowed({ status });
  const readOnly = locked || isPublishing;

  const applyJdPdfText = useCallback(
    (result, fileName) => {
      setDescription(result.text);
      toast({
        title: `JD imported from ${fileName}`,
        description: `${result.page_count} page${result.page_count === 1 ? '' : 's'} · ${result.char_count.toLocaleString()} characters`,
        variant: 'success',
      });
      if (result.truncated) {
        toast({
          title: 'JD was longer than 50,000 characters and has been trimmed to fit.',
          variant: 'warning',
        });
      }
    },
    [toast],
  );

  const handleJdPdfFile = useCallback(
    async (file) => {
      if (!file || readOnly || jdPdfBusy) return;
      setJdPdfError(null);
      const isPdf = file.type === 'application/pdf' || /\.pdf$/i.test(file.name || '');
      if (!isPdf) {
        setJdPdfError('That file is not a PDF. Upload a .pdf job description.');
        return;
      }
      if (file.size > 10 * 1024 * 1024) {
        setJdPdfError('PDF must be 10 MB or smaller.');
        return;
      }
      setJdPdfBusy(true);
      try {
        const result = await adminApi.extractJdFromPdf(file);
        if (!result?.text) throw new Error('The server returned no text for that PDF.');
        if (description.trim()) {
          setJdOverwrite({ result, fileName: file.name });
        } else {
          applyJdPdfText(result, file.name);
        }
      } catch (err) {
        setJdPdfError(friendlyErrorMessage(err, 'Could not read that PDF.'));
      } finally {
        setJdPdfBusy(false);
      }
    },
    [readOnly, jdPdfBusy, description, applyJdPdfText],
  );

  useEffect(() => {
    const controller = draftSave.current;
    return () => {
      controller.cancelAll();
    };
  }, []);

  // Keep a sync snapshot for beforeunload / visibility flush (effects close over stale state).
  formSnapshotRef.current = {
    packageId: packageId || loadPackageId || null,
    corporateId,
    title,
    description,
    targetRole,
    reportPlan,
    openTime,
    closeTime,
    cartIds,
    moduleOverrides,
    customQuestions,
    status,
  };

  useEffect(() => {
    if (skipCacheWrite.current) {
      skipCacheWrite.current = false;
      return undefined;
    }
    if (publishLeaving.current || status === 'published') return undefined;
    const cacheKey = packageId || loadPackageId || null;
    const timer = window.setTimeout(() => {
      writeSuiteDraft(cacheKey, {
        corporateId,
        title,
        description,
        targetRole,
        reportPlan,
        openTime,
        closeTime,
        cartIds,
        moduleOverrides,
        customQuestions,
      });
    }, 400);
    return () => window.clearTimeout(timer);
  }, [
    corporateId,
    title,
    description,
    targetRole,
    reportPlan,
    openTime,
    closeTime,
    cartIds,
    moduleOverrides,
    customQuestions,
    packageId,
    loadPackageId,
    status,
  ]);

  useEffect(() => {
    const flush = () => {
      const snap = formSnapshotRef.current;
      if (publishLeaving.current || snap.status === 'published') return;
      writeSuiteDraft(snap.packageId, {
        corporateId: snap.corporateId,
        title: snap.title,
        description: snap.description,
        targetRole: snap.targetRole,
        reportPlan: snap.reportPlan,
        openTime: snap.openTime,
        closeTime: snap.closeTime,
        cartIds: snap.cartIds,
        moduleOverrides: snap.moduleOverrides,
        customQuestions: snap.customQuestions,
      });
    };
    const onVisibility = () => {
      if (document.visibilityState === 'hidden') flush();
    };
    window.addEventListener('beforeunload', flush);
    document.addEventListener('visibilitychange', onVisibility);
    return () => {
      window.removeEventListener('beforeunload', flush);
      document.removeEventListener('visibilitychange', onVisibility);
    };
  }, []);

  const exitLockedEditor = useCallback(() => {
    if (publishLeaving.current) return;
    publishLeaving.current = true;
    draftSave.current.cancelAll();
    skipSave.current = true;
    const snap = formSnapshotRef.current;
    clearSuiteDraft(snap.packageId);
    clearSuiteDraft(null);
    setStatus('published');
    setSaveState('idle');
    toast({
      title: 'This suite is already published',
      description: 'Published suites are locked, so further edits were not saved.',
      variant: 'warning',
    });
    navigate(snap.corporateId ? `/admin/corporates/${snap.corporateId}` : '/admin/corporates', {
      replace: true,
    });
  }, [navigate, toast]);

  const cartQuestionsFor = useCallback(
    (mod) => {
      if (!mod) return [];
      if (Array.isArray(moduleOverrides[mod.id])) return moduleOverrides[mod.id];
      return Array.isArray(mod.questions) ? mod.questions : [];
    },
    [moduleOverrides],
  );

  const addModule = useCallback(
    async (mod, nextIds) => {
      if (
        !mod?.id ||
        locked ||
        publishInFlight.current ||
        publishLeaving.current ||
        selectedIds.has(mod.id)
      ) {
        return;
      }
      setCartIds((prev) => (Array.isArray(nextIds) ? nextIds : [...prev, mod.id]));
      // Eager local snapshot for every module kind so suite edits stay isolated.
      setModuleOverrides((prev) => {
        if (prev[mod.id]) return prev;
        const qs = Array.isArray(mod.questions) ? structuredClone(mod.questions) : [];
        return { ...prev, [mod.id]: qs };
      });
      if (packageId) {
        try {
          const result = await pendingWrites.current.track(
            adminApi.addTemplateToPackage(packageId, mod.id),
          );
          if (publishLeaving.current) return;
          // Only adopt server questions when the user has not started editing this module.
          if (Array.isArray(result.questions)) {
            setModuleOverrides((prev) => {
              const current = prev[mod.id];
              const untouched =
                !current ||
                (Array.isArray(mod.questions) &&
                  current.length === mod.questions.length &&
                  current.every((q, i) => (q.prompt || q.text) === (mod.questions[i]?.prompt || mod.questions[i]?.text)));
              if (!untouched) return prev;
              return { ...prev, [mod.id]: result.questions };
            });
          }
        } catch (err) {
          if (publishLeaving.current) return;
          if (isPackageLockedError(err)) {
            exitLockedEditor();
            return;
          }
          // Already attached is fine; other errors surface to the user.
          if (!String(err.message || '').toLowerCase().includes('already')) {
            toast({
              title: friendlyErrorMessage(err, 'Could not add this assessment to the suite.'),
              variant: 'error',
            });
          }
        }
      }
    },
    [locked, selectedIds, packageId, toast, exitLockedEditor],
  );

  const onModuleQuestionsChange = useCallback((moduleId, nextQuestions) => {
    setModuleOverrides((prev) => ({ ...prev, [moduleId]: nextQuestions }));
  }, []);

  const syncCustomToMaster = useCallback(
    async (index, templateId) => {
      const q = customQuestions[index];
      if (!q || !String(q.prompt || '').trim() || !templateId) return;
      try {
        await adminApi.syncQuestionToMaster(templateId, {
          prompt: q.prompt,
          question_type: q.question_type,
          options: (q.options || []).filter(Boolean),
          correct_answer_or_rubric: q.correct_answer_or_rubric || '',
          evaluated_competency: q.evaluated_competency || 'Technical',
          weight: Number(q.weight) || 3,
        });
        setCustomQuestions((prev) =>
          prev.map((row, i) => (i === index ? { ...row, syncedToMaster: true } : row)),
        );
        toast({ title: 'Saved to Standard Library', variant: 'success' });
        const refreshed = await cachedQuery(
          PACKAGE_MODULES_QUERY_KEY,
          () => adminApi.listGlobalModules(),
          { force: true },
        );
        setModules(refreshed || []);
      } catch (err) {
        toast({
          title: friendlyErrorMessage(err, 'Could not save this question to the Standard Library.'),
          variant: 'error',
        });
      }
    },
    [customQuestions, toast],
  );

  const scheduleError = useMemo(
    () => scheduleWindowError(openTime, closeTime),
    [openTime, closeTime],
  );

  // Keep the gate aligned when route hydration / first create updates packageId.
  useEffect(() => {
    if (packageId) draftIdGate.current.setId(packageId);
  }, [packageId]);

  // Read the latest form via formSnapshotRef so this callback identity stays
  // stable; field edits schedule via a separate effect without recreating persist.
  const persist = useCallback(async ({ fromPublish = false } = {}) => {
    const snap = formSnapshotRef.current;
    const windowError = scheduleWindowError(snap.openTime, snap.closeTime);
    if (
      publishLeaving.current ||
      (publishInFlight.current && !fromPublish) ||
      !isPackageSaveAllowed({ status: snap.status, isLocked: locked }) ||
      !snap.corporateId ||
      !String(snap.title || '').trim() ||
      windowError
    ) {
      return null;
    }

    const buildPayload = (source) => {
      const schedulePayload = {
        open_time: fromSriLankaInputValue(source.openTime),
        close_time: fromSriLankaInputValue(source.closeTime),
      };
      const customPayload = (source.customQuestions || [])
        .filter((q) => String(q.prompt || '').trim())
        .map((q) => ({
          id: q.id || undefined,
          prompt: q.prompt,
          question_type: q.question_type,
          options: (q.options || []).filter(Boolean),
          correct_answer_or_rubric: q.correct_answer_or_rubric || '',
          evaluated_competency: q.evaluated_competency || 'Technical',
          weight: Number(q.weight) || 3,
        }));
      const overridesPayload = {};
      (source.cartIds || []).forEach((id) => {
        if (Array.isArray(source.moduleOverrides?.[id])) {
          overridesPayload[id] = source.moduleOverrides[id];
        }
      });
      return {
        corporate_id: source.corporateId,
        title: String(source.title).trim(),
        description: source.description,
        ...schedulePayload,
        target_role: String(source.targetRole || '').trim() || null,
        report_plan: normalizeReportPlan(source.reportPlan),
        module_ids: source.cartIds,
        custom_questions: customPayload,
        module_question_overrides: overridesPayload,
      };
    };

    setSaveState('saving');
    const gate = draftIdGate.current;
    const write = async () => {
      let pkgId = gate.getId();
      if (!pkgId) {
        // First create is not abortable — aborting mid-POST leaves orphan drafts while
        // React state still has no id, so the next blur would POST again.
        pkgId = await gate.ensureCreated(async () => {
          const created = await adminApi.saveDraftPackage(buildPayload(snap), null);
          return created;
        });
        if (publishLeaving.current) return null;
        setPackageId(pkgId);
        if (!loadPackageId && pkgId) {
          writeSuiteDraft(null, {
            corporateId: snap.corporateId,
            title: snap.title,
            description: snap.description,
            targetRole: snap.targetRole,
            reportPlan: snap.reportPlan,
            openTime: snap.openTime,
            closeTime: snap.closeTime,
            cartIds: snap.cartIds,
            moduleOverrides: snap.moduleOverrides,
            customQuestions: snap.customQuestions,
          });
          migrateSuiteDraft(pkgId);
          skipSave.current = true;
          skipCacheWrite.current = true;
          navigate(`/admin/packages/edit/${pkgId}?draftId=${pkgId}`, { replace: true });
        }
      }

      // Always PUT the latest snapshot once we have an id (covers waiters whose
      // form advanced while the shared create was in flight).
      const latest = formSnapshotRef.current;
      const signal = draftSave.current.beginRequest();
      const saved = await adminApi.saveDraftPackage(buildPayload(latest), pkgId, { signal });
      if (publishLeaving.current) return null;
      if (saved?.id && saved.id !== pkgId) {
        gate.setId(saved.id);
        setPackageId(saved.id);
      }
      setSaveState('saved');
      return saved || { id: pkgId };
    };
    try {
      return await pendingWrites.current.track(write());
    } catch (err) {
      if (isAbortError(err) || publishLeaving.current) return null;
      if (isPackageLockedError(err)) {
        exitLockedEditor();
        return null;
      }
      console.error(err);
      setSaveState('error');
      throw err;
    }
  }, [locked, loadPackageId, navigate, exitLockedEditor]);

  useEffect(() => {
    if (skipSave.current) {
      skipSave.current = false;
      return undefined;
    }
    if (
      publishLeaving.current ||
      publishInFlight.current ||
      !isPackageSaveAllowed({ status, isLocked: locked })
    ) {
      return undefined;
    }
    const controller = draftSave.current;
    controller.schedule(() => {
      // persist() already logs and flips the editor to the visible "error"
      // save state before rethrowing; this only prevents an unhandled rejection.
      persist().catch(() => {});
    }, 900);
    setSaveState((prev) => (prev === 'idle' ? 'idle' : 'saving'));
    return () => {
      // Only clear the debounce timer here — abort in-flight on publish/unmount.
      controller.clearScheduled();
    };
  }, [
    persist,
    status,
    locked,
    corporateId,
    title,
    description,
    targetRole,
    reportPlan,
    openTime,
    closeTime,
    cartIds,
    moduleOverrides,
    customQuestions,
    packageId,
  ]);

  const onComposerAdd = useCallback(
    (moduleId, nextIds) => {
      const mod = moduleById.get(moduleId);
      if (mod) addModule(mod, nextIds);
    },
    [addModule, moduleById],
  );

  const removeFromCart = useCallback((id) => {
    setCartIds((prev) => prev.filter((m) => m !== id));
    setModuleOverrides((prev) => {
      const next = { ...prev };
      delete next[id];
      return next;
    });
  }, []);

  const previewOverrides = useMemo(() => {
    const out = {};
    cartIds.forEach((id) => {
      if (Array.isArray(moduleOverrides[id]) && moduleOverrides[id].length > 0) {
        out[id] = moduleOverrides[id];
      }
    });
    return out;
  }, [cartIds, moduleOverrides]);

  const onPublish = async () => {
    if (publishInFlight.current || publishLeaving.current) return;
    setPublishError(null);
    if (scheduleError) {
      setPublishError(scheduleError);
      return;
    }
    if (!cart.length && !customQuestions.some((q) => String(q.prompt || '').trim())) {
      setPublishError('Add a module or custom question');
      return;
    }
    publishInFlight.current = true;
    setIsPublishing(true);
    try {
      // Drop the pending debounce but let in-flight PUT / add-template calls land:
      // aborting client-side does not stop the server, so they could still commit
      // (or 503 on the row lock) while publish runs.
      draftSave.current.clearScheduled();
      await pendingWrites.current.settle();
      if (publishLeaving.current) return;
      const saved = await persist({ fromPublish: true });
      if (publishLeaving.current) return;
      const id = saved?.id || draftIdGate.current.getId() || packageId;
      if (!id) {
        setPublishError('Save a draft first');
        return;
      }
      draftSave.current.cancelAll();
      const published = await adminApi.publishDraftPackage(id);
      publishLeaving.current = true;
      draftSave.current.cancelAll();
      skipSave.current = true;
      clearSuiteDraft(id);
      clearSuiteDraft(null);
      setStatus('published');
      toast({
        title: 'Suite published',
        description: published.access_code
          ? `Access code ${published.access_code}. Share links are on the company page.`
          : 'Share links are on the company page.',
        variant: 'success',
      });
      const destCorporateId = corporateId || saved?.corporate_id;
      if (destCorporateId) {
        navigate(`/admin/corporates/${destCorporateId}`, { replace: true });
      } else {
        navigate('/admin/corporates', { replace: true });
      }
    } catch (err) {
      if (isPackageLockedError(err)) {
        exitLockedEditor();
        return;
      }
      setPublishError(friendlyErrorMessage(err, 'Publish failed. Please try again.'));
    } finally {
      publishInFlight.current = false;
      setIsPublishing(false);
    }
  };

  const onUpdateDraft = async () => {
    setPublishError(null);
    if (scheduleError) {
      setPublishError(scheduleError);
      return;
    }
    setIsUpdating(true);
    try {
      await persist();
    } catch (err) {
      setPublishError(friendlyErrorMessage(err, 'Update failed'));
    } finally {
      setIsUpdating(false);
    }
  };

  const onDiscardDraft = () => {
    if (locked) return;
    setDiscardOpen(true);
  };

  const removeCustomQuestion = (index) => {
    setCustomQuestions((prev) => prev.filter((_, i) => i !== index));
  };

  const confirmDiscardDraft = () => {
    setDiscardOpen(false);
    if (locked) return;
    draftSave.current.cancelAll();
    skipSave.current = true;
    skipCacheWrite.current = true;
    clearSuiteDraft(packageId || loadPackageId || null);
    clearSuiteDraft(null);
    setCorporateId('');
    setTitle('');
    setDescription('');
    setTargetRole('');
    setReportPlan(DEFAULT_REPORT_PLAN);
    setOpenTime('');
    setCloseTime('');
    setCartIds([]);
    setModuleOverrides({});
    setCustomQuestions([]);
    setSaveState('idle');
    setPublishError(null);
    toast({ title: 'Draft discarded', variant: 'success' });
    if (packageId || loadPackageId) {
      navigate('/admin/packages/create', { replace: true });
    }
  };

  const reviewUrl = share?.review_path
    ? `${window.location.origin}${share.review_path}`
    : '';

  return (
    <div className="flex flex-col gap-3 lg:h-[calc(100vh-5.5rem)] lg:min-h-[32rem]">
      <div className="flex flex-wrap items-center justify-between gap-x-3 gap-y-2 shrink-0">
        <h1 className="text-xl font-semibold tracking-normal text-slate-900 dark:text-slate-100">Suite Builder</h1>
        <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
          <Badge variant={locked ? 'locked' : 'draft'} showDot>
            {locked ? 'Published (Locked)' : 'Draft (Editable)'}
          </Badge>
          <div className="inline-flex items-center gap-1.5 text-xs text-slate-500 dark:text-slate-400 font-mono" aria-live="polite">
            {saveState === 'saving' && (
              <>
                <span className="h-1.5 w-1.5 rounded-full bg-indigo-500 animate-pulse" aria-hidden />
                Saving...
              </>
            )}
            {saveState === 'saved' && !locked && (
              <>
                <Check className="w-3.5 h-3.5 text-emerald-600 dark:text-emerald-400" aria-hidden />
                Draft
              </>
            )}
          </div>
          <Button
            size="sm"
            variant="ghost"
            onClick={() => setPreviewOpen(true)}
            disabled={cartIds.length === 0}
            title={cartIds.length === 0 ? 'Add a module to preview' : 'Preview the candidate flow'}
          >
            <Eye className="w-3.5 h-3.5" />
            Live Preview
          </Button>
          {!locked && packageId && (
            <Button
              size="sm"
              variant="secondary"
              onClick={onUpdateDraft}
              disabled={isUpdating || isPublishing}
              isLoading={isUpdating}
            >
              Update Draft
            </Button>
          )}
          {!locked && (
            <Button size="sm" variant="ghost" onClick={onDiscardDraft} disabled={isPublishing}>
              Discard Draft
            </Button>
          )}
          <Button
            size="sm"
            variant="primary"
            onClick={onPublish}
            disabled={locked || isPublishing}
            isLoading={isPublishing}
          >
            Publish
          </Button>
        </div>
      </div>

      {publishError && (
        <p className="text-sm text-danger shrink-0" role="alert">
          {publishError}
        </p>
      )}

      {share && (
        <div className="shrink-0 rounded-lg border border-slate-200 dark:border-slate-800 bg-surface px-3 py-2.5 grid grid-cols-1 sm:grid-cols-2 gap-2 text-xs">
          <div>
            <p className="uppercase tracking-wider text-slate-500 dark:text-slate-400">Access code</p>
            <p className="mt-0.5 font-mono tabular-nums text-foreground">{share.access_code}</p>
          </div>
          <div className="min-w-0">
            <p className="uppercase tracking-wider text-slate-500 dark:text-slate-400">HR review</p>
            <p className="mt-0.5 font-mono text-foreground truncate">{reviewUrl}</p>
          </div>
        </div>
      )}

      <ComposerDndProvider
        cartIds={cartIds}
        locked={readOnly}
        catalogById={catalogById}
        onReorder={setCartIds}
        onAdd={onComposerAdd}
      >
      <div className="grid grid-cols-1 gap-3 lg:flex-1 lg:grid-cols-[minmax(0,1fr)_minmax(0,1.1fr)] lg:min-h-0">
        <section className="rounded-lg border border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900 flex flex-col lg:min-h-0">
          <div className="px-3 py-2.5 border-b border-slate-200 dark:border-slate-800">
            <p className="uppercase tracking-wider text-xs text-slate-500 dark:text-slate-400 mb-2">
              Published Modules
            </p>
            <Input
              icon={Search}
              placeholder="Search assessments"
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              aria-label="Search assessments"
            />
          </div>
          <div className="max-h-[60vh] overflow-y-auto lg:max-h-none lg:flex-1">
            <ComposerLibraryPane
              modules={catalog}
              search={search}
              selectedIds={selectedIds}
              locked={readOnly}
              onAdd={(id) => {
                const mod = moduleById.get(id);
                if (mod) addModule(mod);
              }}
            />
          </div>
        </section>

        <section className="rounded-lg border border-slate-200 dark:border-slate-800 bg-surface flex flex-col lg:min-h-0">
          <div className="px-3 py-2.5 border-b border-slate-200 dark:border-slate-800 space-y-3 shrink-0 lg:max-h-[55%] lg:overflow-y-auto">
            <p className="uppercase tracking-wider text-xs text-slate-500 dark:text-slate-400">Assessment Suite</p>
            <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
              <div>
                <label className="uppercase tracking-wider text-xs text-slate-500 dark:text-slate-400 mb-1.5 block" htmlFor="company">
                  Company
                </label>
                <CompanySelect
                  corporates={corporates}
                  value={corporateId}
                  disabled={readOnly}
                  onChange={setCorporateId}
                />
                <p id="company-help" className="mt-1.5 text-xs text-slate-400 dark:text-slate-500">
                  Select a client. To add a new client, create them on the Dashboard first.
                </p>
              </div>
              <Input
                label="Suite Title"
                value={title}
                disabled={readOnly}
                onChange={(e) => setTitle(e.target.value)}
                placeholder="Junior Data Analyst"
              />
              <Input
                label="Target role"
                value={targetRole}
                disabled={readOnly}
                onChange={(e) => setTargetRole(e.target.value)}
                placeholder="Analyst"
              />
              <div>
                <label
                  className="uppercase tracking-wider text-xs text-slate-500 dark:text-slate-400 mb-1.5 block"
                  htmlFor="report-plan"
                >
                  Client plan
                </label>
                <select
                  id="report-plan"
                  value={reportPlan}
                  disabled={readOnly}
                  onChange={(e) => setReportPlan(normalizeReportPlan(e.target.value))}
                  aria-describedby="report-plan-help"
                  className={`${fieldClass} h-9 disabled:opacity-50`}
                >
                  {REPORT_PLAN_OPTIONS.map((option) => (
                    <option key={option.value} value={option.value}>
                      {option.label}
                    </option>
                  ))}
                </select>
                <p id="report-plan-help" className="mt-1.5 text-xs text-slate-400 dark:text-slate-500">
                  Sets the candidate report: Essentials for Plan A, Full for Plans B and C.
                </p>
              </div>
              <Input
                label="Opens (IST / GMT+5:30)"
                type="datetime-local"
                value={openTime}
                disabled={readOnly}
                onChange={(e) => setOpenTime(e.target.value)}
              />
              <Input
                label="Closes (IST / GMT+5:30)"
                type="datetime-local"
                value={closeTime}
                disabled={readOnly}
                onChange={(e) => setCloseTime(e.target.value)}
                error={scheduleError || undefined}
              />
            </div>
            <p className="text-xs text-slate-400 dark:text-slate-500">
              {locked
                ? 'To change the deadline of a live suite, use Extend deadline in Assessment History.'
                : 'Leave blank for no limit. Candidates cannot start before the open time or begin new modules after the close time.'}
            </p>

            <div>
              <div className="flex items-center justify-between gap-2 mb-1.5">
                <label
                  htmlFor="role-assessment-brief"
                  className="uppercase tracking-wider text-xs text-slate-500 dark:text-slate-400"
                >
                  Role Assessment Brief
                </label>
                {!locked && (
                  <div className="flex items-center gap-1">
                    <input
                      ref={jdPdfInputRef}
                      type="file"
                      accept=".pdf,application/pdf"
                      className="hidden"
                      aria-label="Upload job description PDF"
                      onChange={(e) => {
                        const file = e.target.files?.[0];
                        e.target.value = '';
                        void handleJdPdfFile(file);
                      }}
                    />
                    <Button
                      type="button"
                      size="sm"
                      variant="ghost"
                      onClick={() => jdPdfInputRef.current?.click()}
                      disabled={jdPdfBusy}
                      isLoading={jdPdfBusy}
                      title="Extract the job description text from a PDF"
                    >
                      <Upload className="w-3.5 h-3.5" aria-hidden />
                      Upload JD (PDF)
                    </Button>
                    <Button
                      type="button"
                      size="sm"
                      variant="ghost"
                      onClick={() => setDescription((prev) => insertRoleBriefTemplate(prev))}
                      disabled={hasRoleBriefTemplate(description)}
                      title={
                        hasRoleBriefTemplate(description)
                          ? 'Template already inserted'
                          : 'Insert the standard brief headings'
                      }
                    >
                      <FileText className="w-3.5 h-3.5" aria-hidden />
                      Insert Brief Template
                    </Button>
                  </div>
                )}
              </div>
              <div
                onDragOver={(e) => {
                  if (readOnly) return;
                  e.preventDefault();
                  setJdPdfDragOver(true);
                }}
                onDragLeave={() => setJdPdfDragOver(false)}
                onDrop={(e) => {
                  e.preventDefault();
                  setJdPdfDragOver(false);
                  if (readOnly) return;
                  void handleJdPdfFile(e.dataTransfer.files?.[0]);
                }}
                className={jdPdfDragOver ? 'rounded-md ring-2 ring-primary/60 ring-offset-1' : undefined}
              >
                <textarea
                  id="role-assessment-brief"
                  rows={5}
                  maxLength={50000}
                  disabled={readOnly}
                  value={description}
                  onChange={(e) => setDescription(e.target.value)}
                  placeholder="Position details, role description, assessment requirements and HR contact. Used for role-fit scoring. Or drop a JD PDF here."
                  aria-describedby="role-assessment-brief-help"
                  className={`${fieldClass} resize-y min-h-24 max-h-[40vh] font-sans leading-relaxed disabled:opacity-60`}
                />
              </div>
              {jdPdfError && (
                <p className="mt-1.5 text-xs text-danger" role="alert">
                  {jdPdfError}
                </p>
              )}
              <p id="role-assessment-brief-help" className="mt-1.5 text-xs text-slate-400 dark:text-slate-500">
                {description.length.toLocaleString()} / 50,000 characters
              </p>
            </div>
          </div>

          <div className="p-3 space-y-3 lg:flex-1 lg:overflow-y-auto">
            <ComposerSequence
              cartIds={cart.map((m) => m.id)}
              locked={readOnly}
              emptyState={
                <div className="rounded-md border border-dashed border-slate-200 dark:border-slate-800 px-3 py-8 text-center">
                  <p className="text-xs uppercase tracking-wider text-slate-500 dark:text-slate-400">No assessments yet</p>
                  <p className="text-sm text-muted mt-1">
                    Drag published modules here, or use Add. Drag to set the candidate sequence.
                  </p>
                </div>
              }
              renderItem={(id, handle) => {
                const mod = moduleById.get(id);
                if (!mod) return null;
                return (
                  <ModuleChip
                    mod={mod}
                    dragHandle={handle}
                    questions={cartQuestionsFor(mod)}
                    editable={!readOnly}
                    onQuestionsChange={!readOnly ? onModuleQuestionsChange : undefined}
                    onRemove={readOnly ? undefined : removeFromCart}
                  />
                );
              }}
            />

            <div className="pt-1">
              <div className="flex flex-col gap-2 mb-2">
                <div className="flex items-center justify-between gap-2">
                  <p className="uppercase tracking-wider text-xs text-slate-500 dark:text-slate-400">
                    Select from Standard Library
                  </p>
                </div>
                {!locked && (
                  <div className="flex items-center gap-2">
                    <select
                      className={`${fieldClass} h-9 flex-1`}
                      value={libraryPickId}
                      onChange={(e) => setLibraryPickId(e.target.value)}
                      aria-label="Select technical assessment from the Standard Library"
                    >
                      <option value="">Technical assessment…</option>
                      {technicalModules.map((m) => (
                        <option key={m.id} value={m.id} disabled={selectedIds.has(m.id)}>
                          {m.title}
                          {selectedIds.has(m.id) ? ' (in suite)' : ''}
                        </option>
                      ))}
                    </select>
                    <Button
                      type="button"
                      size="sm"
                      variant="secondary"
                      disabled={readOnly || !libraryPickId || selectedIds.has(libraryPickId)}
                      onClick={() => {
                        const mod = moduleById.get(libraryPickId);
                        if (mod) {
                          addModule(mod);
                          setLibraryPickId('');
                        }
                      }}
                    >
                      Add
                    </Button>
                  </div>
                )}
              </div>

              <div className="flex items-center justify-between mb-2">
                <p className="uppercase tracking-wider text-xs text-slate-500 dark:text-slate-400">Custom technical</p>
                {!locked && (
                  <Button
                    type="button"
                    variant="ghost"
                    size="sm"
                    disabled={readOnly}
                    onClick={() => setCustomQuestions((prev) => [...prev, emptyCustom()])}
                  >
                    <Plus className="w-3.5 h-3.5" />
                    Add
                  </Button>
                )}
              </div>
              <ul className="divide-y divide-slate-200 dark:divide-slate-800">
                {customQuestions.map((q, index) => (
                  <li key={q.id || index} className="space-y-2 py-3 first:pt-0 last:pb-0">
                    <div className="flex items-start gap-2">
                      <span className="text-2xs font-mono tabular-nums text-slate-500 dark:text-slate-400 mt-2">
                        {String(index + 1).padStart(2, '0')}
                      </span>
                      <textarea
                        rows={2}
                        disabled={readOnly}
                        className={`${fieldClass} resize-y min-h-12`}
                        placeholder="Question prompt"
                        value={q.prompt}
                        onChange={(e) => {
                          const next = [...customQuestions];
                          next[index] = { ...q, prompt: e.target.value };
                          setCustomQuestions(next);
                        }}
                      />
                      {!locked && (
                        <button
                          type="button"
                          disabled={!String(q.prompt || '').trim() || q.syncedToMaster}
                          title={
                            q.syncedToMaster
                              ? 'Already saved to Standard Library'
                              : 'Save to Standard Library'
                          }
                          aria-label="Save to Standard Library"
                          onClick={() => {
                            const technicalInCart = cart.filter(
                              (m) => (m.module_kind || '').toLowerCase() === 'technical',
                            );
                            if (technicalInCart.length === 0) {
                              toast({
                                title: 'Add a technical assessment to the suite first',
                                variant: 'warning',
                              });
                              return;
                            }
                            if (technicalInCart.length === 1) {
                              void syncCustomToMaster(index, technicalInCart[0].id);
                              return;
                            }
                            setSyncTargetId(technicalInCart[0].id);
                            setSyncModal({ index });
                          }}
                          className="p-1.5 rounded text-slate-500 dark:text-slate-400 hover:text-primary disabled:opacity-40"
                        >
                          <Save className="w-3.5 h-3.5" />
                        </button>
                      )}
                      <button
                        type="button"
                        disabled={readOnly}
                        onClick={() => {
                          // Blank rows go immediately; anything with content needs a confirm.
                          if (!String(q.prompt || '').trim()) {
                            removeCustomQuestion(index);
                            return;
                          }
                          setRemoveCustomIndex(index);
                        }}
                        className="p-1.5 rounded text-slate-500 dark:text-slate-400 hover:text-danger disabled:opacity-40"
                        aria-label="Remove question"
                      >
                        <Trash2 className="w-3.5 h-3.5" />
                      </button>
                    </div>
                    <div className="grid grid-cols-2 gap-2">
                      <select
                        disabled={readOnly}
                        className={`${fieldClass} h-9`}
                        value={q.question_type}
                        onChange={(e) => {
                          const next = [...customQuestions];
                          next[index] = { ...q, question_type: e.target.value };
                          setCustomQuestions(next);
                        }}
                      >
                        <option value="mcq">MCQ</option>
                        <option value="open_ended">Open</option>
                      </select>
                      <input
                        type="number"
                        min={1}
                        max={5}
                        disabled={readOnly}
                        className={`${fieldClass} h-9 tabular-nums`}
                        value={q.weight}
                        onChange={(e) => {
                          const next = [...customQuestions];
                          next[index] = { ...q, weight: Number(e.target.value) || 3 };
                          setCustomQuestions(next);
                        }}
                      />
                    </div>
                    {q.question_type === 'mcq' && (
                      <div className="grid grid-cols-1 gap-1.5">
                        {(q.options || ['', '', '', '']).map((opt, oi) => (
                          <input
                            key={oi}
                            disabled={readOnly}
                            className={`${fieldClass} h-8`}
                            placeholder={`Option ${oi + 1}`}
                            value={opt}
                            onChange={(e) => {
                              const opts = [...(q.options || [])];
                              opts[oi] = e.target.value;
                              const next = [...customQuestions];
                              next[index] = { ...q, options: opts };
                              setCustomQuestions(next);
                            }}
                          />
                        ))}
                      </div>
                    )}
                    {q.question_type === 'open_ended' && (
                      <textarea
                        rows={2}
                        disabled={readOnly}
                        className={`${fieldClass} resize-y`}
                        placeholder="Rubric"
                        value={q.correct_answer_or_rubric}
                        onChange={(e) => {
                          const next = [...customQuestions];
                          next[index] = { ...q, correct_answer_or_rubric: e.target.value };
                          setCustomQuestions(next);
                        }}
                      />
                    )}
                  </li>
                ))}
              </ul>
            </div>
          </div>
        </section>
      </div>
      </ComposerDndProvider>

      <LivePreviewDrawer
        open={previewOpen}
        onOpenChange={setPreviewOpen}
        packageTitle={title.trim() || 'Untitled suite'}
        moduleIds={cartIds}
        moduleOverrides={previewOverrides}
      />

      <Modal
        isOpen={Boolean(jdOverwrite)}
        onClose={() => setJdOverwrite(null)}
        title="Replace current brief?"
        actions={
          <>
            <Button variant="ghost" onClick={() => setJdOverwrite(null)}>
              Keep current text
            </Button>
            <Button
              onClick={() => {
                if (jdOverwrite) applyJdPdfText(jdOverwrite.result, jdOverwrite.fileName);
                setJdOverwrite(null);
              }}
            >
              Replace with PDF text
            </Button>
          </>
        }
      >
        <div className="p-4">
          <p className="text-sm text-slate-700 dark:text-slate-300">
            Importing this PDF will replace the Role Assessment Brief text you already have.
          </p>
        </div>
      </Modal>

      <Modal
        isOpen={discardOpen}
        onClose={() => setDiscardOpen(false)}
        title="Discard draft?"
        actions={
          <>
            <Button type="button" variant="secondary" size="sm" onClick={() => setDiscardOpen(false)}>
              Keep editing
            </Button>
            <Button type="button" variant="danger" size="sm" onClick={confirmDiscardDraft}>
              Discard draft
            </Button>
          </>
        }
      >
        <p className="text-sm text-neutral-600 dark:text-neutral-300">
          Title, modules, custom questions, and schedule changes will be cleared from this browser. This
          cannot be undone.
        </p>
      </Modal>

      <Modal
        isOpen={removeCustomIndex !== null}
        onClose={() => setRemoveCustomIndex(null)}
        title="Remove custom question?"
        actions={
          <>
            <Button type="button" variant="secondary" size="sm" onClick={() => setRemoveCustomIndex(null)}>
              Cancel
            </Button>
            <Button
              type="button"
              variant="danger"
              size="sm"
              onClick={() => {
                if (removeCustomIndex !== null) removeCustomQuestion(removeCustomIndex);
                setRemoveCustomIndex(null);
              }}
            >
              Remove question
            </Button>
          </>
        }
      >
        <p className="text-sm text-neutral-600 dark:text-neutral-300">
          Question {removeCustomIndex !== null ? String(removeCustomIndex + 1).padStart(2, '0') : ''}
          {removeCustomIndex !== null && customQuestions[removeCustomIndex]?.prompt ? (
            <>
              {' '}
              (<span className="font-semibold text-foreground">
                {String(customQuestions[removeCustomIndex].prompt).slice(0, 80)}
                {String(customQuestions[removeCustomIndex].prompt).length > 80 ? '…' : ''}
              </span>)
            </>
          ) : null}{' '}
          will be removed from this suite draft. Copies already saved to the Standard Library are not
          affected.
        </p>
      </Modal>

      <Modal
        isOpen={Boolean(syncModal)}
        onClose={() => setSyncModal(null)}
        title="Save to Standard Library"
        actions={
          <>
            <Button variant="ghost" onClick={() => setSyncModal(null)}>
              Cancel
            </Button>
            <Button
              disabled={!syncTargetId}
              onClick={() => {
                if (syncModal == null) return;
                void syncCustomToMaster(syncModal.index, syncTargetId);
                setSyncModal(null);
              }}
            >
              Save
            </Button>
          </>
        }
      >
        <div className="p-4 space-y-3">
          <p className="text-sm text-slate-700 dark:text-slate-300">
            Choose which technical assessment should receive this question.
          </p>
          <select
            className={`${fieldClass} h-10`}
            value={syncTargetId}
            onChange={(e) => setSyncTargetId(e.target.value)}
            aria-label="Target assessment"
          >
            {cart
              .filter((m) => (m.module_kind || '').toLowerCase() === 'technical')
              .map((m) => (
                <option key={m.id} value={m.id}>
                  {m.title}
                </option>
              ))}
          </select>
        </div>
      </Modal>
    </div>
  );
}
