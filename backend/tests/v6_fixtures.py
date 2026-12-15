"""Shared MindQ report v6 narrative pieces for tests (prompt v6, section 5)."""
from __future__ import annotations

from typing import Any


def interview_items(count: int = 4, *, linked_to: str | None = None) -> list[dict[str, Any]]:
    """Structured interview focus items that pass every v6 check.

    Args:
        count: How many items to return.
        linked_to: Override for every item's ``linked_to``.

    Returns:
        ``InterviewFocusItem``-shaped dicts.
    """
    topics = [
        ("Prioritising shifting work", "Typical challenge: Shifting priorities"),
        ("Analytical trade-offs", "Priority: Analytical thinking and problem solving (Critical)"),
        ("Working with the team", "Work involves: Working closely with their own team"),
        ("Owning client follow-up", "Main responsibility 1: Manage client accounts"),
        ("Handling sensitive information", "Working condition: Confidential information"),
        ("Learning new tools", "Requirement: Tools used in the job"),
    ]
    out: list[dict[str, Any]] = []
    for index in range(count):
        topic, link = topics[index % len(topics)]
        out.append(
            {
                "topic": topic,
                "linked_to": linked_to or link,
                "why": f"The job names this element, so it is worth exploring ({index + 1}).",
                "questions": [
                    f"Walk me through how you handled a recent piece of work involving {topic.lower()}."
                ],
                "listen_for": "Specific steps, who they involved, and the outcome.",
            }
        )
    return out


def coverage_for(
    rows: list[dict[str, Any]], *, assessed: bool | dict[str, bool] = True
) -> list[dict[str, Any]]:
    """Priority coverage entries matching role_alignment rows.

    Args:
        rows: ``role_alignment`` dicts (capability_key, label, importance).
        assessed: One flag for all rows, or a per-capability mapping.

    Returns:
        ``CoverageItem``-shaped dicts in the same order.
    """
    out: list[dict[str, Any]] = []
    for row in rows:
        key = row["capability_key"]
        flag = assessed.get(key, True) if isinstance(assessed, dict) else assessed
        out.append(
            {
                "capability_key": key,
                "capability_label": row["capability_label"],
                "importance": row["importance"],
                "assessed": flag,
            }
        )
    return out
