import React from 'react';
import { HELD_SECTION_TEXT, SECTION_BADGES } from './report-copy';

/**
 * Sections added by the MindQ report prompt v6: priority coverage (Essentials),
 * structured interview focus cards, and the plain bullet sections (work
 * environment, support suggestions, verify separately, reliability notes).
 * `backend/app/templates/report.html` renders the same markup for the PDF.
 */

const KEEP_TOGETHER = 'break-inside-avoid print:break-inside-avoid print:break-after-auto';

/**
 * @typedef {import('./report-v6-data').CoverageRow} CoverageRow
 * @typedef {import('./report-v6-data').InterviewItem} InterviewItem
 */

/** @param {{ children: React.ReactNode, badge?: string | null, className?: string }} props */
export function SectionTitle({ children, badge = null, className = '' }) {
  return (
    <h2 className={`mq-section-title ${className}`.trim()}>
      {children}
      {badge && <span className="mq-badge">{badge}</span>}
    </h2>
  );
}

/** Placeholder printed in place of a section held for MindQ review. */
export function HeldSection() {
  return <p className="mq-fallback mq-held">{HELD_SECTION_TEXT}</p>;
}

/** @param {{ rows: CoverageRow[] }} props */
export function PriorityCoverageList({ rows }) {
  return (
    <ul className="mq-coverage-grid">
      {rows.map((row) => (
        <li key={row.key} className={`mq-coverage-row ${KEEP_TOGETHER}`}>
          <span className="mq-coverage-name">
            <span className="mq-coverage-label">{row.label}</span>
            <span className="mq-coverage-importance">{row.importanceLabel}</span>
          </span>
          {row.assessed ? (
            <span className="mq-pill mq-pill-assessed">Assessed</span>
          ) : (
            <span className="mq-pill mq-pill-not-assessed">Not assessed</span>
          )}
        </li>
      ))}
    </ul>
  );
}

/** @param {{ items: InterviewItem[] }} props */
export function InterviewFocusCards({ items }) {
  return (
    <div className="mq-ifa-stack">
      {items.map((item, index) => (
        <article
          key={`${item.topic}-${index}`}
          className={`mq-ifa-card ${KEEP_TOGETHER}`}
          data-pdf-block
        >
          <div className="mq-ifa-top">
            <h3 className="mq-ifa-topic">{item.topic}</h3>
            <span className="mq-ifa-index">{String(index + 1).padStart(2, '0')}</span>
          </div>
          {item.linkedTo && (
            <p className={`mq-ifa-link${item.notAssessed ? ' mq-ifa-link-not-assessed' : ''}`}>
              {item.linkedTo}
            </p>
          )}
          {item.why && <p className="mq-ifa-why">Why: {item.why}</p>}
          <div className="mq-ifa-ask">
            <p className="mq-ifa-ask-label">Ask</p>
            {item.questions.map((question) => (
              <p key={question} className="mq-ifa-question">
                {`“${question}”`}
              </p>
            ))}
          </div>
          {item.listenFor && (
            <p className="mq-ifa-listen">
              <strong>Listen for:</strong> {item.listenFor}
            </p>
          )}
        </article>
      ))}
    </div>
  );
}

/**
 * A titled bullet section (work environment, support, verify, reliability).
 * Renders nothing when empty and not held.
 *
 * @param {{ title: string, items: string[], held?: boolean, badgeKey?: string | null, className: string }} props
 */
export function DotListSection({ title, items, held = false, badgeKey = null, className }) {
  if (!held && items.length === 0) return null;
  return (
    <section className={`mq-block ${className} ${KEEP_TOGETHER}`} aria-label={title} data-pdf-block>
      <SectionTitle badge={badgeKey ? SECTION_BADGES[badgeKey] : null}>{title}</SectionTitle>
      {held ? (
        <HeldSection />
      ) : (
        <ul className="mq-dot-list">
          {items.map((item) => (
            <li key={item}>{item}</li>
          ))}
        </ul>
      )}
    </section>
  );
}
