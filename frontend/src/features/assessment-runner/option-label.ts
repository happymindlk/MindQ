/**
 * Leading exam-style letter prefix in imported option text: "A. ", "b) ",
 * "(C) ". Only A–E followed by `.` or `)` and whitespace, so text such as
 * "A lot" or "E-mail first" is never touched.
 */
const OPTION_LETTER_PREFIX = /^\s*\(?[A-Ea-e][.)]\s+/;

/**
 * Display label for an answer option without a school-exam letter prefix.
 * The stored / submitted option value is unchanged.
 *
 * @param option - Raw option text as stored on the question.
 * @returns The text to show the candidate.
 */
export function displayOptionText(option: string): string {
  const stripped = option.replace(OPTION_LETTER_PREFIX, '');
  return stripped.trim() ? stripped : option;
}
