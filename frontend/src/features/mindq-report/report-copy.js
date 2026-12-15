export const REPORT_TITLE = 'Assessment Report';

export const REPORT_FILE_PREFIX = 'MindQ Report';

export const CATEGORY_ORDER = ['Cognitive', 'Personality', 'Behavioral', 'Technical'];

export const FOOTER_NOTICE_PREFIX =
  'This is an auto-generated MindQ report. It is confidential and prepared for the named client only. It cannot be reproduced, edited or redistributed without the written consent of ';

export const FOOTER_ENTITY = 'MindQ (Pvt.) Ltd.';

export const FOOTER_NOTICE_SUFFIX =
  ' It must not be entered into other automated tools to make decisions about candidates.';

// Joined form kept for callers and copy assertions that expect a single string.
export const FOOTER_NOTICE = `${FOOTER_NOTICE_PREFIX}${FOOTER_ENTITY}${FOOTER_NOTICE_SUFFIX}`;

export const FIT_DISCLAIMER =
  'This assessment is not an indication of whether the candidate is a good fit. This report is merely an analysis of assessment results. You need to conduct the necessary interviews to decide whether the candidate is the ideal candidate.';

export const RESPONSIBLE_USE_STATEMENT =
  "This report is one input to be considered alongside the candidate's CV, interviews and references. It contains no hiring recommendation, fit score or ranking. Results reflect self-description and short tasks completed at one point in time, and they do not predict future behaviour. Candidates who need adjustments to take the assessments should be accommodated.";

// v6 section 6, block 4 (full tier only, under Role alignment).
export const ALIGNMENT_LABEL_NOTE =
  'The labels in this section describe how the assessment results align with what the job asks. They are not scores, and they are not a pass or fail.';

// v6 section 6, block 5 (both tiers, under Interview focus areas).
export const INTERVIEW_NOTE =
  'These are suggested questions for a structured, job-related interview. Ask every candidate for this role the same core questions, and do not discuss assessment results with the candidate during the interview.';

// v6 section 6, block 6 (essentials tier only, under Priority coverage).
export const COVERAGE_NOTE =
  'This report is based on one assessment from each category. Priorities marked "Not assessed" were not measured and are included in the interview focus areas.';

// v6 section 9.2: printed in place of a section held for MindQ review.
export const HELD_SECTION_TEXT = 'This section is being prepared by the MindQ team';

export const TIER_LABELS = Object.freeze({
  essentials: 'Essentials report',
  full: 'Full report',
});

/** Section badges shown in the Essentials / Full layout designs. */
export const SECTION_BADGES = Object.freeze({
  priorityCoverage: 'New',
  workEnvironment: 'New',
  supportSuggestions: 'New',
  reliabilityNotes: 'New',
  interviewFocus: 'Updated',
});

// Section titles, in report order (v6 section 7: Essentials and Full layouts).
export const SECTION_TITLES = Object.freeze({
  takeaways: 'Key takeaways',
  summary: 'Executive summary',
  priorityCoverage: 'Priority coverage',
  roleAlignment: 'Role alignment',
  results: 'Results by assessment',
  technical: 'Technical assessment detail',
  strengths: 'Strengths',
  areas: 'Areas to explore',
  workEnvironment: 'Work environment notes',
  interviewFocus: 'Interview focus areas',
  supportSuggestions: 'Support suggestions',
  verifySeparately: 'Verify separately',
  reliabilityNotes: 'Reliability notes',
  responsibleUse: 'Responsible use',
});

/**
 * Display text for the four alignment values. One violet family, darkest to
 * lightest, never red / amber / green (see report-styles `.mq-align-*`).
 */
export const ALIGNMENT_DISPLAY = Object.freeze({
  results_strongly_align: 'Results strongly align',
  results_partly_align: 'Results partly align',
  results_show_less_alignment: 'Results show less alignment',
  not_assessed: 'Not assessed',
});

export const IMPORTANCE_DISPLAY = Object.freeze({
  critical: 'Critical',
  important: 'Important',
  helpful: 'Helpful',
});

export const CONFIDENCE_DISPLAY = Object.freeze({
  high: 'High confidence',
  moderate: 'Moderate confidence',
  low: 'Low confidence',
});

export const ROLE_ALIGNMENT_EMPTY = 'Role alignment is not available for this report.';
export const INTERVIEW_FOCUS_EMPTY = 'No interview focus areas recorded yet.';
