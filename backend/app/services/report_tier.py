"""Report tier for the MindQ report (prompt v6).

The tier is set by code from the client's plan for the package, never inferred
by Gemini and never derived from how many assessments a candidate completed: a
Plan B candidate who finished three assessments still gets the full tier.
"""
from __future__ import annotations

from typing import Any, Literal

ReportTier = Literal["essentials", "full"]
ReportPlan = Literal["A", "B", "C"]

REPORT_PLANS: tuple[ReportPlan, ...] = ("A", "B", "C")
DEFAULT_REPORT_PLAN: ReportPlan = "B"


def normalize_report_plan(plan: Any) -> ReportPlan:
    """Coerce a stored or submitted plan value to ``A`` / ``B`` / ``C``.

    Args:
        plan: Raw plan value (any case, may be None).

    Returns:
        The plan letter; unknown or empty values fall back to ``B``.
    """
    text = str(plan or "").strip().upper()
    return text if text in REPORT_PLANS else DEFAULT_REPORT_PLAN  # type: ignore[return-value]


def report_tier_for_plan(plan: Any) -> ReportTier:
    """Map a client plan onto the report tier.

    Args:
        plan: Package plan (``A``, ``B`` or ``C``).

    Returns:
        ``essentials`` for Plan A, ``full`` for Plans B and C.
    """
    return "essentials" if normalize_report_plan(plan) == "A" else "full"


def report_tier_for_package(package: Any) -> ReportTier:
    """Report tier for a package row (``full`` when there is no package).

    Args:
        package: ``Package`` ORM row or None.

    Returns:
        The tier set by the package's plan.
    """
    return report_tier_for_plan(getattr(package, "report_plan", None))
