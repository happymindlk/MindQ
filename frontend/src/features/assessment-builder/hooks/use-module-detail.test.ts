import { act, renderHook, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { AssessmentModuleDetail } from '../types/module';
import type { QuestionPayload, TemplateQuestion } from '../types/question';

const api = vi.hoisted(() => ({
  getModule: vi.fn(),
  updateQuestion: vi.fn(),
  createQuestion: vi.fn(),
  deactivateQuestion: vi.fn(),
}));

vi.mock('../api/library-api', () => ({ libraryApi: api }));

import { useModuleDetail } from './use-module-detail';

function question(id: string, position: number, facet: string): TemplateQuestion {
  return {
    id,
    template_id: 'm1',
    question_text: id,
    question_type: 'mcq',
    position,
    is_active: true,
    question_payload: { facet },
    builder_payload: null,
  };
}

function detail(questions: TemplateQuestion[]): AssessmentModuleDetail {
  return {
    id: 'm1',
    questions,
    questionCount: questions.length,
    facetCount: 1,
  } as unknown as AssessmentModuleDetail;
}

const payload = { type: 'mcq' } as unknown as QuestionPayload;

describe('useModuleDetail question saves', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    api.getModule.mockResolvedValue(detail([question('q1', 0, 'A'), question('q2', 1, 'A')]));
  });

  async function mounted() {
    const hook = renderHook(() => useModuleDetail('m1'));
    await waitFor(() => expect(hook.result.current.module).not.toBeNull());
    expect(api.getModule).toHaveBeenCalledTimes(1);
    return hook;
  }

  it('merges an updated question without refetching the module', async () => {
    const { result } = await mounted();
    api.updateQuestion.mockResolvedValue({ ...question('q2', 1, 'B'), question_text: 'edited' });

    let updated: AssessmentModuleDetail | null = null;
    await act(async () => {
      updated = await result.current.saveQuestion(payload, 'q2');
    });

    expect(api.getModule).toHaveBeenCalledTimes(1);
    expect(result.current.module?.questions.map((q) => q.question_text)).toEqual(['q1', 'edited']);
    expect(updated).toMatchObject({ questionCount: 2, facetCount: 2 });
  });

  it('appends created questions and drops removed ones locally', async () => {
    const { result } = await mounted();
    api.createQuestion.mockResolvedValue(question('q3', 2, 'C'));
    api.deactivateQuestion.mockResolvedValue({ ...question('q1', 0, 'A'), is_active: false });

    await act(async () => {
      await result.current.saveQuestion(payload, null);
    });
    expect(result.current.module?.questions.map((q) => q.id)).toEqual(['q1', 'q2', 'q3']);

    let afterRemove: AssessmentModuleDetail | null = null;
    await act(async () => {
      afterRemove = await result.current.removeQuestion('q1');
    });
    expect(result.current.module?.questions.map((q) => q.id)).toEqual(['q2', 'q3']);
    expect(afterRemove).toMatchObject({ questionCount: 2, facetCount: 2 });
    expect(api.getModule).toHaveBeenCalledTimes(1);
  });
});
