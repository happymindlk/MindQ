# MindQ report design guide

For your developer. The layout lives in the report template, not in the Gemini prompt. The sample PDF shows the direction.

## Brand colours (sampled from the logo gradient)
| Role | Hex |
|---|---|
| Violet (gradient start, primary) | #7449E0 |
| Orchid (gradient midpoint) | #B563B5 |
| Coral (gradient end, accent) | #FB7D8B |
| Ink (headings) | #1F1B3A |
| Body text | #3D3A55 |
| Muted text | #6E6A86 |
| Lines and borders | #E7E3F3 |
| Violet tint (cards, strengths box) | #F5F2FD |
| Coral tint (areas-to-explore box) | #FFF1F3 |

Brand gradient: 90 degrees, #7449E0 to #FB7D8B. Use it for the top bar, the bar-chart fills and the small heading marker only.

## Typography
Bricolage Grotesque (the supplied variable font) throughout. Candidate name 24 pt bold; section headings 11 pt bold, uppercase, letter-spaced; body 10.5 pt, line height 1.5; footers 7.4 pt. The font is licensed under the SIL Open Font License, so embedding it in PDFs is allowed.

## Alignment labels: no pass-or-fail colours
Do not use red, amber or green for the four labels, because that reads as a verdict. Use one violet family, darkest to lightest:
- Results strongly align: #5B33C9, white text
- Results partly align: #8F6BEB, white text
- Results show less alignment: #E4DCF8, #5B33C9 text
- Not assessed: white, dashed grey outline

Use the same rule for the areas-to-explore box (coral tint, not red) and for band legends.

## Layout
- A4, 16 mm side margins, 4 mm gradient bar at the top of every page, logo top left.
- Page 1: candidate name, headline in a violet-tint callout, three takeaway cards, executive summary, role alignment table with the label note beneath.
- Page 2 onward: results by assessment (bars, gradient fill, band text on the right, never a percentage or overall average), strengths and areas to explore side by side, interview focus areas, verify separately, responsible-use box.
- Footer on every page: the Q icon, the two fixed notices from section 6 of the prompt file, and the page number.
- Radar or circle charts (Big Five, interpersonal circle) use violet for the candidate's shape, light violet grid lines and no red or green.

## Logo use
Full wordmark top left, about 9 mm high, on white. The Q icon alone in the footer. Keep clear space equal to the height of the "i" dot around the logo, and never place it on the gradient.
