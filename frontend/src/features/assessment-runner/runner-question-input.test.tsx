import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import type { RunnerQuestion } from '../assessment-builder/api/library-api';
import { displayOptionText } from './option-label';
import { RunnerQuestionInput } from './runner-question-input';

function likert(overrides: Partial<RunnerQuestion> = {}): RunnerQuestion {
  return {
    id: 'l1',
    text: 'I plan ahead',
    type: 'likert',
    options: [],
    allow_multiple: false,
    media_url: null,
    likert_label_1: null,
    likert_label_5: null,
    ...overrides,
  };
}

describe('RunnerQuestionInput likert', () => {
  it('renders all five custom labels and emits the 1-based index, not the label', async () => {
    const onChange = vi.fn();
    const labels = ['Never', 'Rarely', 'Sometimes', 'Often', 'Always'];
    render(<RunnerQuestionInput question={likert({ scale_labels: labels })} value={undefined} disabled={false} onChange={onChange} />);
    for (const label of labels) expect(screen.getByText(label)).toBeInTheDocument();
    await userEvent.setup().click(screen.getByRole('radio', { name: /often/i }));
    expect(onChange).toHaveBeenCalledWith(4);
  });

  it('falls back to IPIP anchors when the item carries no labels', () => {
    render(<RunnerQuestionInput question={likert()} value={3} disabled={false} onChange={() => undefined} />);
    expect(screen.getByRole('radio', { name: '1 of 5: Very Inaccurate' })).toBeInTheDocument();
    expect(screen.getByRole('radio', { name: '3 of 5: Neither Inaccurate nor Accurate' })).toHaveAttribute(
      'aria-checked',
      'true',
    );
  });

  it('emits custom option values instead of the 1-based index', async () => {
    const onChange = vi.fn();
    const labels = ['Never', 'Rarely', 'Sometimes', 'Often', 'Always'];
    render(
      <RunnerQuestionInput
        question={likert({ scale_labels: labels, scale_values: [0, 25, 50, 75, 100] })}
        value={undefined}
        disabled={false}
        onChange={onChange}
      />,
    );
    await userEvent.setup().click(screen.getByRole('radio', { name: /often/i }));
    expect(onChange).toHaveBeenCalledWith(75);
  });

  it('renders seven Personal Initiative anchors and emits 7', async () => {
    const onChange = vi.fn();
    const labels = [
      'Totally Disagree',
      'Disagree',
      'Moderately Disagree',
      'Neither',
      'Moderately Agree',
      'Agree',
      'Totally Agree',
    ];
    render(<RunnerQuestionInput question={likert({ scale_labels: labels })} value={undefined} disabled={false} onChange={onChange} />);
    expect(screen.getAllByRole('radio')).toHaveLength(7);
    await userEvent.setup().click(screen.getByRole('radio', { name: /7 of 7/i }));
    expect(onChange).toHaveBeenCalledWith(7);
  });

  it('builds a full agreement scale from legacy endpoint labels', () => {
    render(
      <RunnerQuestionInput
        question={likert({ likert_label_1: 'Strongly Disagree', likert_label_5: 'Strongly Agree' })}
        value={undefined}
        disabled
        onChange={() => undefined}
      />,
    );
    expect(screen.getByText('Neutral')).toBeInTheDocument();
    expect(screen.getAllByRole('radio').every((r) => (r as HTMLButtonElement).disabled)).toBe(true);
  });
});

function choice(overrides: Partial<RunnerQuestion> = {}): RunnerQuestion {
  return {
    id: 'c1',
    text: 'How would you respond?',
    type: 'mcq',
    options: ['Lead the team', 'Ask for help', 'Wait it out', 'Escalate'],
    allow_multiple: false,
    media_url: null,
    likert_label_1: null,
    likert_label_5: null,
    ...overrides,
  };
}

describe('RunnerQuestionInput answer options', () => {
  it('renders options without A, B, C, D letter badges or prefixes', () => {
    render(<RunnerQuestionInput question={choice()} value={undefined} disabled={false} onChange={() => undefined} />);
    const radios = screen.getAllByRole('radio');
    expect(radios).toHaveLength(4);
    for (const radio of radios) {
      expect(radio.textContent).not.toMatch(/^\s*\(?[A-E][.)]?\s/);
    }
    for (const letter of ['A', 'B', 'C', 'D', 'E']) {
      expect(screen.queryByText(letter, { exact: true })).not.toBeInTheDocument();
    }
  });

  it('strips exam-style letter prefixes from option text but submits the stored value', async () => {
    const onChange = vi.fn();
    const options = ['A. Lead the team', 'b) Ask for help', '(C) Wait it out', 'D. Escalate', 'E) Ignore it'];
    render(
      <RunnerQuestionInput question={choice({ options })} value={undefined} disabled={false} onChange={onChange} />,
    );
    expect(screen.getByRole('radio', { name: 'Lead the team' })).toBeInTheDocument();
    expect(screen.getByRole('radio', { name: 'Wait it out' })).toBeInTheDocument();
    expect(screen.queryByText(/^A\. /)).not.toBeInTheDocument();
    await userEvent.setup().click(screen.getByRole('radio', { name: 'Ask for help' }));
    expect(onChange).toHaveBeenCalledWith('b) Ask for help');
  });

  it.each([
    ['A lot of the time', 'A lot of the time'],
    ['E-mail the client first', 'E-mail the client first'],
    ['A.', 'A.'],
    ['  (a) Plan ahead', 'Plan ahead'],
  ])('displayOptionText(%j) → %j', (input, expected) => {
    expect(displayOptionText(input)).toBe(expected);
  });

  it('strips prefixes on SJT options too', () => {
    render(
      <RunnerQuestionInput
        question={choice({ type: 'sjt', options: ['A) Talk to them', 'B) Report it'] })}
        value={undefined}
        disabled={false}
        onChange={() => undefined}
      />,
    );
    expect(screen.getByRole('radio', { name: 'Talk to them' })).toBeInTheDocument();
  });
});

describe('RunnerQuestionInput 7-point likert layout', () => {
  const SEVEN = [
    'Totally Disagree',
    'Disagree',
    'Moderately Disagree',
    'Neither disagree or agree',
    'Moderately Agree',
    'Agree',
    'Totally Agree',
  ];

  function renderSeven() {
    return render(
      <RunnerQuestionInput
        question={likert({ text: 'I regularly seek out new ways to improve my life.', scale_labels: SEVEN })}
        value={undefined}
        disabled={false}
        onChange={() => undefined}
      />,
    );
  }

  it('lets every card and label shrink and wrap instead of overflowing', () => {
    const { container } = renderSeven();
    const radios = screen.getAllByRole('radio');
    expect(radios).toHaveLength(7);
    for (const radio of radios) expect(radio).toHaveClass('min-w-0');
    const labels = container.querySelectorAll('[data-likert-label]');
    expect(labels).toHaveLength(7);
    for (const label of labels) {
      expect(label).toHaveClass('min-w-0', 'wrap-break-word', 'hyphens-auto');
    }
    expect(screen.getByText('Moderately Disagree')).toHaveClass('wrap-break-word');
    expect(screen.getByText('Moderately Agree')).toHaveClass('wrap-break-word');
  });

  it('uses a 4-column tablet grid and the full 7-column row only from md up', () => {
    renderSeven();
    const group = screen.getByRole('radiogroup', { name: 'Likert scale' });
    expect(group).toHaveClass('grid-cols-1', 'sm:grid-cols-4', 'md:grid-cols-7', 'gap-1.5', 'md:gap-2');
    expect(group).not.toHaveClass('sm:grid-cols-7');
    expect(group).toHaveAttribute('data-scale-points', '7');
  });

  it('tightens padding and label size on 7-option cards only', () => {
    renderSeven();
    const third = screen.getByRole('radio', { name: '3 of 7: Moderately Disagree' });
    expect(third).toHaveClass('sm:px-1.5', 'sm:py-2.5');
    expect(screen.getByText('Moderately Disagree')).toHaveClass('sm:text-sm', 'md:text-[13px]');
  });

  it('keeps the 5-point layout unchanged', () => {
    render(<RunnerQuestionInput question={likert()} value={undefined} disabled={false} onChange={() => undefined} />);
    const group = screen.getByRole('radiogroup', { name: 'Likert scale' });
    expect(group).toHaveClass('sm:grid-cols-5', 'gap-2');
    expect(screen.getAllByRole('radio')[0]).toHaveClass('sm:px-2', 'min-w-0');
  });
});
