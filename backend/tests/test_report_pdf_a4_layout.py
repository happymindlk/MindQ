"""A4 page set-up and pagination rules of the downloaded MindQ report PDF.

The PDF is WeasyPrint output of ``app/templates/report.html``; these checks pin
the print contract: an explicit A4 sheet, 16 mm side margins that leave exactly
178 mm of content width, content that cannot widen past that width, cards that
never split across pages, headings that never end a page, and no app chrome.
"""

import re

import pytest

from app.services.report_service import ReportService

_LONG = "https://careers.example.com/roles/associate-product-strategist/" + "x" * 80


def _report(**overrides):
    report = {
        "candidate_id": "00000000-0000-0000-0000-000000000001",
        "candidate_full_name": "Jane Doe",
        "candidate_email": "jane@example.com",
        "target_role": "Analyst",
        "company_name": "Acme",
        "synthesis_status": "ok",
        "total_assessments_completed": 1,
        "headline": "Results align with the analytical priority.",
        "key_takeaways": ["Takeaway one.", "Takeaway two.", "Takeaway three."],
        "executive_summary": "Summary text.",
        "role_alignment": [
            {
                "capability_key": "cap_analytical",
                "capability_label": "Analytical thinking",
                "importance": "critical",
                "alignment": "results_partly_align",
                "confidence": "moderate",
                "evidence": "Mid-scale reasoning results.",
            }
        ],
        "strengths": ["Clear reasoning."],
        "areas_to_explore": ["May prefer clear guidance."],
        "interview_focus_areas": ["Handling shifting priorities"],
        "verify_separately": ["SQL proficiency"],
        "competency_breakdown": [
            {
                "category": "Cognitive",
                "assessment_name": "CogniCheck",
                "score": 81.3,
                "display_score": "81.3",
                "band": "High",
                "performance_summary": "Strong.",
            }
        ],
        "custom_questions": [
            {
                "prompt": "Describe your approach.",
                "score": 70,
                "response_summary": "An answer.",
                "ai_evaluation": "Structured approach.",
                "ai_eval_status": "ok",
            }
        ],
    }
    report.update(overrides)
    return report


@pytest.fixture(scope="module")
def css() -> str:
    html = ReportService.render_report_html(_report())
    match = re.search(r"<style>(.*?)</style>", html, re.S)
    assert match, "report template has no <style> block"
    without_comments = re.sub(r"/\*.*?\*/", " ", match.group(1), flags=re.S)
    return re.sub(r"\s+", " ", without_comments)


def _rules(css: str) -> list[tuple[list[str], str]]:
    """Top-level-ish rules as (selector list, declarations); nested at-rules skipped."""
    rules = []
    for selectors, body in re.findall(r"([^{}]+)\{([^{}]*)\}", css):
        rules.append(([part.strip() for part in selectors.split(",")], body))
    return rules


def _rule(css: str, selector: str, declaration: str = "") -> tuple[list[str], str]:
    """First rule listing ``selector`` (exactly) whose body contains ``declaration``."""
    for selectors, body in _rules(css):
        if selector in selectors and declaration in body:
            return selectors, body
    raise AssertionError(f"no CSS rule for {selector!r} with {declaration!r}")


def _mm(value: str) -> float:
    return float(value.removesuffix("mm"))


def test_page_is_explicit_a4_portrait_with_balanced_side_margins(css):
    page = re.search(r"@page \{(.*?)@bottom-left", css).group(1)
    assert "size: A4 portrait;" in page
    top, right, bottom, left = re.search(r"margin: (\S+) (\S+) (\S+) (\S+);", page).groups()
    assert right == left == "16mm"
    # Bottom margin holds the running footer (Q icon, notices, page number).
    assert _mm(bottom) > _mm(top) > 0
    # 210 mm sheet - 2 x 16 mm margins = 178 mm content box.
    assert 210 - _mm(left) - _mm(right) == 178
    _rule(css, ".mindq-report", "max-width: 178mm;")


def test_content_cannot_overflow_the_a4_width(css):
    _rule(css, ".mindq-report", "overflow-wrap: break-word;")
    _rule(css, ".mindq-report img", "max-width: 100%;")
    _rule(css, ".mindq-report td", "overflow-wrap: break-word;")
    selectors, _ = _rule(css, ".mq-takeaways", "table-layout: fixed;")
    for table in (".mq-header-top", ".mq-meta-grid", ".mq-takeaways", ".mq-align-table",
                  ".mq-score-row", ".mq-subscale-row", ".mq-q-top", ".mq-strengths-risks"):
        assert table in selectors, f"{table} must use a fixed table layout"


def test_cards_never_split_and_headings_never_end_a_page(css):
    for card in (".mq-q-card", ".mq-takeaways", ".mq-headline", ".mq-score-item",
                 ".mq-strengths-risks", ".mq-responsible-use", ".mq-align-table tr"):
        _rule(css, card, "break-inside: avoid;")
    for heading in ("h2", "h3", ".mq-section-title", ".mq-group-head", ".mq-q-top",
                    ".mq-align-table thead"):
        _rule(css, heading, "break-after: avoid;")
    # A whole results group may span pages; only its rows stay together.
    _rule(css, ".mq-group", "break-inside: auto;")


def test_download_has_no_app_chrome_and_keeps_report_order():
    html = ReportService.render_report_html(_report(key_takeaways=[_LONG, "Two.", "Three."]))
    for chrome in ("<button", "<script", "<nav", "Download PDF", "Sign Out", "print:hidden"):
        assert chrome not in html
    body = html[html.index("<body") :]
    # Long unbroken text is passed through intact; the CSS above wraps it.
    assert _LONG in body
    markers = ["mq-topbar", 'class="mq-footer', "Key takeaways", "Executive summary", "Role alignment",
               "Results by assessment", "Technical assessment detail", "Interview focus areas",
               "Responsible use"]
    positions = [body.index(marker) for marker in markers]
    assert positions == sorted(positions)
