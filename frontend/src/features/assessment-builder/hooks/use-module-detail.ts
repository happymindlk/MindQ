import { useCallback, useEffect, useRef, useState } from 'react';
import { libraryApi } from '../api/library-api';
import type { AssessmentModuleDetail, ModuleSettings } from '../types/module';
import type { QuestionPayload, TemplateQuestion } from '../types/question';
import { friendlyErrorMessage } from '../../../lib/friendly-error';

/**
 * Distinct facets across active questions, mirroring the backend
 * ``_facets_of`` (``facet`` or ``evaluated_competency``, trimmed, non-empty).
 */
function countFacets(questions: TemplateQuestion[]): number {
  const facets = new Set<string>();
  for (const q of questions) {
    const payload = q.question_payload ?? {};
    const raw = payload.facet || payload.evaluated_competency;
    const facet = typeof raw === 'string' ? raw.trim() : raw ? String(raw).trim() : '';
    if (facet) facets.add(facet);
  }
  return facets.size;
}

/**
 * Apply a question mutation to the cached detail without refetching the
 * whole module. Order matches the server (``position``, then insertion).
 */
function withQuestions(
  module: AssessmentModuleDetail,
  questions: TemplateQuestion[],
): AssessmentModuleDetail {
  const active = questions
    .filter((q) => q.is_active)
    .map((q, index) => ({ q, index }))
    .sort((a, b) => a.q.position - b.q.position || a.index - b.index)
    .map(({ q }) => q);
  return {
    ...module,
    questions: active,
    questionCount: active.length,
    facetCount: countFacets(active),
  };
}

function upsertQuestion(
  module: AssessmentModuleDetail,
  saved: TemplateQuestion,
): AssessmentModuleDetail {
  const exists = module.questions.some((q) => q.id === saved.id);
  const next = exists
    ? module.questions.map((q) => (q.id === saved.id ? saved : q))
    : [...module.questions, saved];
  return withQuestions(module, next);
}

export type PendingAction = 'settings' | 'publish' | 'clone' | 'question' | null;

export interface ModuleDetailState {
  module: AssessmentModuleDetail | null;
  loading: boolean;
  error: string | null;
  pending: PendingAction;
  reload: () => Promise<void>;
  saveTitle: (title: string) => Promise<AssessmentModuleDetail>;
  saveDescription: (description: string) => Promise<AssessmentModuleDetail>;
  saveSettings: (settings: ModuleSettings) => Promise<AssessmentModuleDetail>;
  publish: () => Promise<AssessmentModuleDetail>;
  cloneVersion: () => Promise<AssessmentModuleDetail>;
  saveQuestion: (
    payload: QuestionPayload,
    questionId: string | null,
  ) => Promise<AssessmentModuleDetail | null>;
  removeQuestion: (questionId: string) => Promise<AssessmentModuleDetail | null>;
}

/**
 * Detail state for the module open in the editor drawer.
 *
 * Mutations rethrow after resetting `pending` so callers can branch on
 * `ApiError.isModuleLocked` and offer "Clone as New Version".
 *
 * @param moduleId - Module to load, or null when the drawer is closed.
 * @returns Module detail plus lifecycle and question actions.
 */
export function useModuleDetail(moduleId: string | null): ModuleDetailState {
  const [module, setModule] = useState<AssessmentModuleDetail | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [pending, setPending] = useState<PendingAction>(null);
  const currentIdRef = useRef<string | null>(moduleId);
  const moduleRef = useRef<AssessmentModuleDetail | null>(null);
  moduleRef.current = module;

  const reload = useCallback(async () => {
    currentIdRef.current = moduleId;
    if (!moduleId) {
      setModule(null);
      return;
    }
    setLoading(true);
    setError(null);
    try {
      const detail = await libraryApi.getModule(moduleId);
      if (currentIdRef.current === moduleId) setModule(detail);
    } catch (err) {
      if (currentIdRef.current === moduleId) {
        setError(friendlyErrorMessage(err, 'Could not load this module.'));
      }
    } finally {
      if (currentIdRef.current === moduleId) setLoading(false);
    }
  }, [moduleId]);

  useEffect(() => {
    void reload();
  }, [reload]);

  const run = useCallback(async <T,>(action: Exclude<PendingAction, null>, fn: () => Promise<T>): Promise<T> => {
    setPending(action);
    try {
      return await fn();
    } finally {
      setPending(null);
    }
  }, []);

  const requireId = useCallback((): string => {
    if (!moduleId) throw new Error('No module selected.');
    return moduleId;
  }, [moduleId]);

  const saveSettings = useCallback(
    (settings: ModuleSettings) =>
      run('settings', async () => {
        const detail = await libraryApi.updateSettings(requireId(), settings);
        setModule(detail);
        return detail;
      }),
    [requireId, run],
  );

  const saveTitle = useCallback(
    (title: string) =>
      run('settings', async () => {
        const detail = await libraryApi.updateMetadata(requireId(), { title: title.trim() });
        setModule(detail);
        return detail;
      }),
    [requireId, run],
  );

  const saveDescription = useCallback(
    (description: string) =>
      run('settings', async () => {
        const detail = await libraryApi.updateMetadata(requireId(), {
          description: description.trim(),
        });
        setModule(detail);
        return detail;
      }),
    [requireId, run],
  );

  const publish = useCallback(
    () =>
      run('publish', async () => {
        const detail = await libraryApi.publishModule(requireId());
        setModule(detail);
        return detail;
      }),
    [requireId, run],
  );

  const cloneVersion = useCallback(
    () => run('clone', () => libraryApi.cloneVersion(requireId())),
    [requireId, run],
  );

  /**
   * Merge a question mutation into local detail. Falls back to a refetch only
   * when the drawer has no detail for this module (e.g. switched mid-save).
   */
  const applyQuestionChange = useCallback(
    async (
      id: string,
      change: (current: AssessmentModuleDetail) => AssessmentModuleDetail,
    ): Promise<AssessmentModuleDetail | null> => {
      if (currentIdRef.current !== id) return null;
      const current = moduleRef.current;
      if (!current || current.id !== id) {
        await reload();
        return moduleRef.current;
      }
      const next = change(current);
      moduleRef.current = next;
      setModule(next);
      return next;
    },
    [reload],
  );

  // The PUT/POST/DELETE response is the authoritative row, so the follow-up
  // GET of the whole module (every question payload) is unnecessary latency.
  const saveQuestion = useCallback(
    (payload: QuestionPayload, questionId: string | null) =>
      run('question', async () => {
        const id = requireId();
        const saved = questionId
          ? await libraryApi.updateQuestion(id, questionId, payload)
          : await libraryApi.createQuestion(id, payload);
        return applyQuestionChange(id, (current) => upsertQuestion(current, saved));
      }),
    [applyQuestionChange, requireId, run],
  );

  const removeQuestion = useCallback(
    (questionId: string) =>
      run('question', async () => {
        const id = requireId();
        await libraryApi.deactivateQuestion(id, questionId);
        return applyQuestionChange(id, (current) =>
          withQuestions(
            current,
            current.questions.filter((q) => q.id !== questionId),
          ),
        );
      }),
    [applyQuestionChange, requireId, run],
  );

  return {
    module,
    loading,
    error,
    pending,
    reload,
    saveTitle,
    saveDescription,
    saveSettings,
    publish,
    cloneVersion,
    saveQuestion,
    removeQuestion,
  };
}
