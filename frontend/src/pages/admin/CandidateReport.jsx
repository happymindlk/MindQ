import React, { useCallback, useEffect, useMemo, useState } from 'react';
import { useNavigate, useParams } from 'react-router-dom';
import { ArrowLeft, ChevronDown, Download, FileText } from 'lucide-react';
import Badge from '../../components/ui/Badge';
import Button from '../../components/ui/Button';
import EmptyState from '../../components/ui/EmptyState';
import PageHeader from '../../components/ui/PageHeader';
import Skeleton, { SkeletonKpi, SkeletonRows } from '../../components/ui/Skeleton';
import { useToast } from '../../components/ui/useToast';
import { adminApi, candidateStatus, maskEmail } from '../../lib/adminApi';
import { completionLabel } from '../../lib/completion-labels';
import { reportDownloadToast } from '../../features/mindq-report/report-download-toast';
import { friendlyErrorMessage } from '../../lib/friendly-error';
import { usePageTitle } from '../../hooks/use-page-title';

/**
 * Narrative fields of a stored report synthesis; empty when the evaluation is
 * missing, failed, or a pre-synthesis legacy row.
 *
 * @param {{ status?: string, payload?: Record<string, any> } | null | undefined} evaluation
 */
function readSynthesis(evaluation) {
  const payload =
    evaluation && (evaluation.status ?? 'ok') === 'ok' && evaluation.payload
      ? evaluation.payload
      : {};
  const list = (value) =>
    Array.isArray(value) ? value.map((v) => String(v ?? '').trim()).filter(Boolean) : [];
  const summaryByName = {};
  (Array.isArray(payload.competency_breakdown) ? payload.competency_breakdown : []).forEach(
    (item) => {
      const name = item && String(item.assessment_name || '').trim();
      const sentence = item && String(item.performance_summary || '').trim();
      if (name && sentence && !(name in summaryByName)) summaryByName[name] = sentence;
    },
  );
  const summary =
    typeof payload.executive_summary === 'string' ? payload.executive_summary.trim() : '';
  return {
    summary,
    strengths: list(payload.strengths),
    risks: list(payload.areas_to_explore ?? payload.risks_and_antipatterns),
    summaryByName,
    ready: Boolean(summary),
  };
}

function extractAnswer(value) {
  if (value && typeof value === 'object' && !Array.isArray(value)) {
    return value.answer ?? value.value ?? value.selected ?? value;
  }
  return value;
}

function formatAnswer(value) {
  const extracted = extractAnswer(value);
  if (extracted == null || extracted === '') return null;
  if (Array.isArray(extracted)) return extracted.filter(Boolean).join(', ');
  if (typeof extracted === 'object') return JSON.stringify(extracted);
  return String(extracted);
}

function toAnswerSet(value) {
  const extracted = extractAnswer(value);
  if (extracted == null || extracted === '') return new Set();
  const items = Array.isArray(extracted) ? extracted : [extracted];
  return new Set(items.map((item) => String(item).trim()).filter(Boolean));
}

function answersMatch(expected, given) {
  const b = toAnswerSet(given);
  if (b.size === 0) return null;
  const a = toAnswerSet(expected);
  if (a.size === 0) return null;
  if (a.size !== b.size) return false;
  for (const item of a) {
    if (!b.has(item)) return false;
  }
  return true;
}

function questionType(raw) {
  const type = String(raw?.type || raw?.question_type || '').toLowerCase();
  if (type === 'open_ended' || type === 'open' || type === 'scenario' || type === 'technical_open') {
    return 'open';
  }
  if (type === 'likert') return 'likert';
  if (type === 'mcq') return 'mcq';
  return type || 'open';
}

function typeLabel(type) {
  if (type === 'mcq') return 'MCQ';
  if (type === 'likert') return 'Likert';
  if (type === 'open') return 'Open';
  return type;
}

function statusPill(status) {
  if (status === 'completed') {
    return (
      <Badge variant="completed" showDot>
        Completed
      </Badge>
    );
  }
  if (status === 'in_progress') {
    return (
      <Badge variant="active" showDot>
        In Progress
      </Badge>
    );
  }
  if (status === 'incomplete') {
    return <Badge variant="danger">Incomplete</Badge>;
  }
  return <Badge variant="pending">Invited</Badge>;
}

function QuestionRow({ question, defaultOpen = false }) {
  const [open, setOpen] = useState(defaultOpen);
  const type = question.type;
  const answered = question.answerDisplay != null;
  const correct = question.correct;

  return (
    <div className="border-b border-slate-200 dark:border-neutral-800 last:border-b-0">
      <button
        type="button"
        aria-expanded={open}
        onClick={() => setOpen((prev) => !prev)}
        className="w-full flex items-center gap-3 px-3 py-2.5 text-left transition-colors duration-150 ease-out hover:bg-surface-raised flex-wrap sm:flex-nowrap"
      >
        <span className="tabular-data text-2xs text-neutral-500 dark:text-neutral-400 w-8 shrink-0">
          {question.index}
        </span>
        <span className="flex-1 min-w-0 text-sm text-foreground truncate">{question.prompt}</span>
        <Badge variant={type === 'mcq' ? 'info' : type === 'likert' ? 'warning' : 'muted'}>
          {typeLabel(type)}
        </Badge>
        {type === 'mcq' && correct === true && <Badge variant="success">Passed</Badge>}
        {type === 'mcq' && correct === false && <Badge variant="danger">Missed</Badge>}
        {!answered && <Badge variant="muted">Unanswered</Badge>}
        <ChevronDown
          className={`w-4 h-4 text-neutral-400 shrink-0 transition-transform duration-150 ${open ? 'rotate-180' : ''}`}
        />
      </button>
      {open && (
        <div className="px-3 pb-3 pl-11 space-y-3">
          <div>
            <p className="metric-label mb-1">Response</p>
            <p className="text-sm text-foreground whitespace-pre-wrap">
              {question.answerDisplay ?? '—'}
            </p>
          </div>
          {question.feedback && (
            <div className="border-l-2 border-violet-500 pl-3 py-0.5">
              <p className="metric-label mb-1">Rubric</p>
              <p className="text-sm text-foreground/90 whitespace-pre-wrap">{question.feedback}</p>
            </div>
          )}
        </div>
      )}
    </div>
  );
}

export default function CandidateReport() {
  const { candidateId } = useParams();
  const navigate = useNavigate();
  const { toast } = useToast();
  const [data, setData] = useState(null);
  const [isLoading, setIsLoading] = useState(true);
  const [loadError, setLoadError] = useState(null);
  const [downloading, setDownloading] = useState(false);

  const load = useCallback(async () => {
    setIsLoading(true);
    setLoadError(null);
    try {
      const payload = await adminApi.getCandidateScorecard(candidateId);
      setData(payload);
    } catch (err) {
      setLoadError(friendlyErrorMessage(err, 'Failed to load report'));
      setData(null);
    } finally {
      setIsLoading(false);
    }
  }, [candidateId]);

  useEffect(() => {
    load();
  }, [load]);

  const candidate = data?.candidate;
  const status = candidate ? candidateStatus(candidate) : null;
  const synthesis = useMemo(() => readSynthesis(data?.evaluation), [data?.evaluation]);
  usePageTitle(data?.candidate?.full_name);

  const sections = useMemo(() => {
    if (!data) return [];
    const progressById = Object.fromEntries(
      (data.progress || []).map((row) => [row.assessment_id, row]),
    );
    const responses = data.responses || [];

    return (data.assessments || []).map((assessment) => {
      const progress = progressById[assessment.id];
      const questions = (assessment.questions || [])
        .filter((q) => q && typeof q === 'object')
        .map((q, idx) => {
          const type = questionType(q);
          const response = responses.find(
            (row) =>
              String(row.assessment_id) === String(assessment.id) &&
              String(row.question_id) === String(q.id),
          );
          const given = response?.response;
          const correct = type === 'mcq' ? answersMatch(q.correct_answer, given) : null;
          const rubric =
            (typeof q.benchmark_rubric === 'string' && q.benchmark_rubric.trim()) ||
            (type === 'open' && typeof q.correct_answer === 'string' && q.correct_answer.trim()) ||
            null;
          return {
            key: `${assessment.id}-${q.id || idx}`,
            index: `Q${String(idx + 1).padStart(2, '0')}`,
            prompt: q.text || q.prompt || 'Untitled question',
            type,
            answerDisplay: formatAnswer(given),
            correct,
            feedback: rubric,
          };
        });
      return {
        id: assessment.id,
        title: assessment.title,
        score: progress?.score != null ? Number(progress.score) : null,
        notes: synthesis.summaryByName[assessment.title] ?? null,
        questions,
      };
    });
  }, [data, synthesis]);

  const handleDownload = async () => {
    setDownloading(true);
    try {
      toast(reportDownloadToast(await adminApi.downloadReport(candidateId)));
    } catch (err) {
      toast({ title: 'Download failed', description: friendlyErrorMessage(err, 'Could not download the report.'), variant: 'error' });
    } finally {
      setDownloading(false);
    }
  };

  if (isLoading) {
    return (
      <div className="space-y-4">
        <Skeleton className="h-6 w-40" />
        <SkeletonKpi count={3} />
        <SkeletonRows rows={6} />
      </div>
    );
  }

  if (loadError || !candidate) {
    return (
      <EmptyState
        icon={FileText}
        title="Report unavailable"
        description={loadError || 'Candidate not found.'}
        actionLabel="Back to tracker"
        onAction={() => navigate('/admin/history')}
      />
    );
  }

  return (
    <div className="space-y-5">
      <PageHeader
        title={candidate.full_name}
        description={`${maskEmail(candidate.email)} · ${candidate.package_title}`}
        actions={
          <div className="flex items-center gap-2">
            <Button variant="ghost" size="sm" onClick={() => navigate(-1)}>
              <ArrowLeft className="w-3.5 h-3.5" />
              Back
            </Button>
            {(status === 'completed' || candidate?.report_available) && (
              <Button size="sm" isLoading={downloading} onClick={handleDownload}>
                <Download className="w-3.5 h-3.5" />
                Download Report
              </Button>
            )}
          </div>
        }
      />

      <section className="border-b border-border pb-4">
        <div className="flex flex-col sm:flex-row sm:items-end sm:justify-between gap-4">
          <div>
            <p className="text-xs text-neutral-500 dark:text-neutral-400 tabular-data">
              {status === 'incomplete'
                ? completionLabel(candidate)
                : `${candidate.completed_assessments}/${candidate.total_assessments} assessments`}
            </p>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            {statusPill(status)}
            {status === 'completed' && !synthesis.ready && (
              <Badge variant="scoring">Scoring</Badge>
            )}
          </div>
        </div>
      </section>

      {synthesis.summary && (
        <section>
          <h2 className="metric-label mb-2">Executive summary</h2>
          <p className="text-sm text-foreground leading-relaxed max-w-prose">{synthesis.summary}</p>
        </section>
      )}

      {(synthesis.strengths.length > 0 || synthesis.risks.length > 0) && (
        <section className="grid grid-cols-1 sm:grid-cols-2 gap-6 max-w-5xl">
          <div>
            <h2 className="metric-label mb-2">Strengths</h2>
            <ul className="space-y-1.5 text-sm text-foreground max-w-prose">
              {synthesis.strengths.map((item) => (
                <li key={item}>{item}</li>
              ))}
            </ul>
          </div>
          <div>
            <h2 className="metric-label mb-2">Risks &amp; anti-patterns</h2>
            <ul className="space-y-1.5 text-sm text-foreground max-w-prose">
              {synthesis.risks.map((item) => (
                <li key={item}>{item}</li>
              ))}
            </ul>
          </div>
        </section>
      )}

      <section>
        <h2 className="metric-label mb-3">Question review</h2>
        {sections.length === 0 ? (
          <EmptyState
            icon={FileText}
            title="No assessments in this suite"
            description="Add assessments to this suite in the Suite Builder to see a question-by-question review here."
            className="rounded-lg border border-dashed border-border py-8"
          />
        ) : (
          <div className="space-y-3">
            {sections.map((section) => (
              <div
                key={section.id}
                className="rounded-lg border border-slate-200 dark:border-neutral-800 bg-surface overflow-hidden"
              >
                <div className="flex items-center justify-between gap-3 px-3 py-2 border-b border-slate-200 dark:border-neutral-800">
                  <h3 className="min-w-0 truncate text-sm font-medium text-foreground font-display">{section.title}</h3>
                  {section.score != null && (
                    <span className="tabular-data text-xs text-primary font-display">
                      {`${section.score}%`}
                    </span>
                  )}
                </div>
                {section.notes && (
                  <div className="mx-3 mt-3 mb-1 border-l-2 border-primary pl-3 py-0.5">
                    <p className="metric-label mb-1">Assessment notes</p>
                    <p className="text-sm text-foreground/90 max-w-prose break-words">{section.notes}</p>
                  </div>
                )}
                {section.questions.length === 0 ? (
                  <p className="px-3 py-3 text-sm text-muted">
                    No questions recorded. The candidate may not have started this assessment yet.
                  </p>
                ) : (
                  section.questions.map((question, idx) => (
                    <QuestionRow key={question.key} question={question} defaultOpen={idx === 0} />
                  ))
                )}
              </div>
            ))}
          </div>
        )}
      </section>
    </div>
  );
}
