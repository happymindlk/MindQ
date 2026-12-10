"""Deadline-aware candidate completion rules shared by HR, Admin, and reports.

Nothing is persisted here: ``Incomplete`` is derived on read from the
package ``close_time`` and the candidate's ``candidate_progress`` rows, so
the DB CHECK on ``candidate_progress.status`` (NOT_STARTED / IN_PROGRESS /
COMPLETED) stays untouched.

Vocabulary:

* Candidate (package) status: ``invited`` / ``in_progress`` / ``completed`` /
  ``incomplete``.
* Module display status: ``completed`` / ``time_up`` / ``in_progress`` /
  ``not_started``. ``time_up`` is a finalized attempt that ran out of time
  and counts toward the completed total exactly like ``completed``.
"""
from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from types import SimpleNamespace
from datetime import datetime, timezone
from typing import Any, Literal
from uuid import UUID

from sqlalchemy import and_, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.assessment import Assessment
from app.models.candidate import Candidate
from app.models.candidate_progress import CandidateProgress
from app.models.candidate_response import CandidateResponse
from app.models.package import Package

CandidateCompletion = Literal["invited", "in_progress", "completed", "incomplete"]
ModuleDisplayStatus = Literal["completed", "time_up", "in_progress", "not_started"]

COMPLETED = "COMPLETED"
IN_PROGRESS = "IN_PROGRESS"


def _aware(value: object) -> datetime | None:
    """Timezone-aware UTC copy; None for missing or non-datetime values."""
    if not isinstance(value, datetime):
        return None
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def utcnow() -> datetime:
    """Timezone-aware UTC now (patchable in tests)."""
    return datetime.now(timezone.utc)


def deadline_passed(close_time: datetime | None, now: datetime | None = None) -> bool:
    """Whether a package availability window has closed.

    Args:
        close_time: ``packages.close_time`` (None means no fixed deadline).
        now: Reference time; defaults to UTC now.

    Returns:
        True when a deadline exists and ``now`` is at or after it.
    """
    close = _aware(close_time)
    if close is None:
        return False
    return (_aware(now) or utcnow()) >= close


def package_deadline_passed(package: Any, now: datetime | None = None) -> bool:
    """``deadline_passed`` for a package row (None-safe)."""
    if package is None:
        return False
    return deadline_passed(getattr(package, "close_time", None), now)


def candidate_completion(
    *,
    completed: int,
    total: int,
    logged_in: bool,
    deadline_passed: bool = False,
    has_running_timer: bool = False,
) -> CandidateCompletion:
    """Map module counts and the package deadline to a candidate status.

    Args:
        completed: Finalized modules (time-up attempts included).
        total: Modules in the package.
        logged_in: Whether the candidate has entered the portal.
        deadline_passed: Whether the package ``close_time`` has passed.
        has_running_timer: A timed attempt is still counting down; the
            candidate stays ``in_progress`` until it is finalized.

    Returns:
        ``completed`` when every module is finalized, ``incomplete`` after the
        deadline otherwise, else ``in_progress`` / ``invited``.
    """
    if total > 0 and completed >= total:
        return "completed"
    if deadline_passed and total > 0 and not has_running_timer:
        return "incomplete"
    if completed > 0 or logged_in:
        return "in_progress"
    return "invited"


def report_eligible(status: str, completed: int) -> bool:
    """Whether HR/Admin may open or download the MindQ report.

    Args:
        status: Output of ``candidate_completion`` (or the pipeline mapping).
        completed: Finalized module count.

    Returns:
        True for fully completed candidates, and for ``incomplete`` ones with
        at least one finalized module (a 0/Y report has nothing to show).
    """
    if status == "completed":
        return True
    return status == "incomplete" and completed >= 1


def all_questions_answered(answered: int | None, total: int | None) -> bool:
    """True when every question in a module has a saved answer (e.g. 32/32)."""
    try:
        total_n = int(total or 0)
        answered_n = int(answered or 0)
    except (TypeError, ValueError):
        return False
    return total_n > 0 and answered_n >= total_n


def module_display_status(
    progress: Any | None,
    close_time: datetime | None = None,
    *,
    answered: int | None = None,
    total: int | None = None,
) -> ModuleDisplayStatus:
    """Per-module status for HR/Admin views.

    A finalized attempt whose every question was answered is ``completed``
    even when the timer (or package deadline) auto-submitted it: the
    candidate simply waited instead of clicking Complete Assessment.

    Args:
        progress: ``CandidateProgress`` row (or a row-like object) or None.
        close_time: Package deadline; an untimed attempt finalized at the
            deadline renders as ``time_up``.
        answered: Saved non-null answers for the module, when known.
        total: Questions in the module, when known.

    Returns:
        ``completed``, ``time_up``, ``in_progress``, or ``not_started``.
    """
    if progress is None:
        return "not_started"
    status = str(getattr(progress, "status", "") or "").upper()
    if status == COMPLETED:
        if all_questions_answered(answered, total):
            return "completed"
        if bool(getattr(progress, "overtime", False)):
            return "time_up"
        completed_at = _aware(getattr(progress, "completed_at", None))
        expires_at = _aware(getattr(progress, "expires_at", None))
        if completed_at is not None:
            if expires_at is not None and completed_at >= expires_at:
                return "time_up"
            close = _aware(close_time)
            if expires_at is None and close is not None and completed_at >= close:
                return "time_up"
        return "completed"
    if status == IN_PROGRESS:
        return "in_progress"
    return "not_started"


def is_running_timer(progress: Any, now: datetime | None = None) -> bool:
    """True for an IN_PROGRESS timed attempt whose timer has not elapsed."""
    if str(getattr(progress, "status", "") or "").upper() != IN_PROGRESS:
        return False
    expires_at = _aware(getattr(progress, "expires_at", None))
    return expires_at is not None and expires_at > (_aware(now) or utcnow())


@dataclass(frozen=True)
class ModuleProgress:
    """One package module as seen by HR/Admin for one candidate."""

    assessment_id: UUID
    title: str
    position: int
    status: ModuleDisplayStatus
    answered_questions: int
    total_questions: int

    def as_dict(self) -> dict[str, Any]:
        return {
            "assessment_id": self.assessment_id,
            "title": self.title,
            "position": self.position,
            "status": self.status,
            "answered_questions": self.answered_questions,
            "total_questions": self.total_questions,
        }


@dataclass(frozen=True)
class ModuleProgressIndex:
    """Batched per-candidate module progress (three queries, no N+1)."""

    modules: dict[UUID, list[ModuleProgress]] = field(default_factory=dict)
    running_timed: frozenset[UUID] = frozenset()

    def for_candidate(self, candidate_id: UUID) -> list[ModuleProgress]:
        return list(self.modules.get(candidate_id, []))

    def has_running_timer(self, candidate_id: UUID) -> bool:
        return candidate_id in self.running_timed


def build_module_progress(
    *,
    candidate_package: dict[UUID, UUID],
    assessments: Iterable[Any],
    progress_rows: Iterable[Any],
    answered: dict[tuple[UUID, UUID], int],
    close_times: dict[UUID, datetime | None] | None = None,
    now: datetime | None = None,
) -> ModuleProgressIndex:
    """Pure assembly of ``ModuleProgressIndex`` from already-loaded rows.

    Args:
        candidate_package: Candidate id → package id.
        assessments: Rows with ``id``, ``package_id``, ``title``, ``position``,
            ``total_questions``.
        progress_rows: Rows with ``candidate_id``, ``assessment_id``,
            ``status``, ``expires_at``, ``completed_at``, ``overtime``.
        answered: ``(candidate_id, assessment_id)`` → answered question count.
        close_times: Package id → ``close_time``.
        now: Reference time for running-timer detection.

    Returns:
        Modules per candidate in package order, plus running-timer ids.
    """
    by_package: dict[UUID, list[Any]] = {}
    for a in assessments:
        by_package.setdefault(a.package_id, []).append(a)
    for rows in by_package.values():
        rows.sort(key=lambda a: (a.position or 0, str(a.title or "")))

    progress_by_key: dict[tuple[UUID, UUID], Any] = {}
    running: set[UUID] = set()
    for p in progress_rows:
        progress_by_key[(p.candidate_id, p.assessment_id)] = p
        if is_running_timer(p, now):
            running.add(p.candidate_id)

    closes = close_times or {}
    modules: dict[UUID, list[ModuleProgress]] = {}
    for cand_id, pkg_id in candidate_package.items():
        out: list[ModuleProgress] = []
        for a in by_package.get(pkg_id, []):
            prog = progress_by_key.get((cand_id, a.id))
            answered_n = int(answered.get((cand_id, a.id), 0) or 0)
            total_n = int(getattr(a, "total_questions", 0) or 0)
            out.append(
                ModuleProgress(
                    assessment_id=a.id,
                    title=a.title or "",
                    position=int(a.position or 0),
                    status=module_display_status(
                        prog, closes.get(pkg_id), answered=answered_n, total=total_n
                    ),
                    answered_questions=answered_n,
                    total_questions=total_n,
                )
            )
        modules[cand_id] = out
    return ModuleProgressIndex(modules=modules, running_timed=frozenset(running))


def module_progress_stmt(
    candidate_ids: Sequence[UUID],
    *,
    package_ids: Iterable[UUID] | None = None,
    exclude_deleted: bool = False,
):
    """Single SELECT: one row per (candidate, package module).

    Args:
        candidate_ids: Candidates to load.
        package_ids: Their packages; when None, resolved in SQL from
            ``candidates.package_id`` (no extra round trip).
        exclude_deleted: Skip soft-deleted candidates.

    Returns:
        The SQLAlchemy statement (see ``load_module_progress``).
    """
    package_filter = (
        Assessment.package_id.in_(set(package_ids))
        if package_ids is not None
        else Assessment.package_id.in_(
            select(Candidate.package_id).where(Candidate.id.in_(candidate_ids))
        )
    )
    modules_cte = (
        select(
            Assessment.id.label("assessment_id"),
            Assessment.package_id.label("package_id"),
            Assessment.title.label("title"),
            Assessment.position.label("position"),
            func.coalesce(func.jsonb_array_length(Assessment.questions), 0).label(
                "total_questions"
            ),
        )
        .where(package_filter)
        .cte("pkg_modules")
        .prefix_with("MATERIALIZED")
    )
    answered_sq = (
        select(
            CandidateResponse.candidate_id.label("candidate_id"),
            CandidateResponse.assessment_id.label("assessment_id"),
            func.count(CandidateResponse.id).label("answered"),
        )
        .where(
            CandidateResponse.candidate_id.in_(candidate_ids),
            func.jsonb_typeof(CandidateResponse.response) != "null",
        )
        .group_by(CandidateResponse.candidate_id, CandidateResponse.assessment_id)
        .subquery("answered")
    )
    stmt = (
        select(
            Candidate.id.label("candidate_id"),
            modules_cte.c.assessment_id,
            modules_cte.c.package_id,
            modules_cte.c.title,
            modules_cte.c.position,
            modules_cte.c.total_questions,
            CandidateProgress.status,
            CandidateProgress.expires_at,
            CandidateProgress.completed_at,
            CandidateProgress.overtime,
            func.coalesce(answered_sq.c.answered, 0).label("answered"),
            Package.close_time,
            func.now().label("db_now"),
        )
        .select_from(Candidate)
        .join(modules_cte, modules_cte.c.package_id == Candidate.package_id)
        .join(Package, Package.id == Candidate.package_id)
        .outerjoin(
            CandidateProgress,
            and_(
                CandidateProgress.candidate_id == Candidate.id,
                CandidateProgress.assessment_id == modules_cte.c.assessment_id,
            ),
        )
        .outerjoin(
            answered_sq,
            and_(
                answered_sq.c.candidate_id == Candidate.id,
                answered_sq.c.assessment_id == modules_cte.c.assessment_id,
            ),
        )
        .where(Candidate.id.in_(candidate_ids))
    )
    if exclude_deleted:
        stmt = stmt.where(Candidate.deleted_at.is_(None))
    return stmt


async def load_candidate_modules(
    session: AsyncSession, candidate_id: UUID
) -> list[ModuleProgress]:
    """One candidate's module progress in a single round trip.

    The package is resolved inside the query, so callers need no prior
    candidate lookup (Assessment History "Details").

    Args:
        session: Async database session.
        candidate_id: Candidate to load (soft-deleted rows are skipped).

    Returns:
        Modules in package order; empty for unknown / deleted candidates or
        empty packages.
    """
    stmt = module_progress_stmt([candidate_id], exclude_deleted=True)
    rows = (await session.execute(stmt)).all()
    if not rows:
        return []
    index = fold_module_rows(
        rows, candidate_package={candidate_id: rows[0].package_id}
    )
    return index.for_candidate(candidate_id)


async def load_module_progress(
    session: AsyncSession,
    candidates: Sequence[Any],
    close_times: dict[UUID, datetime | None] | None = None,
    now: datetime | None = None,
) -> ModuleProgressIndex:
    """Load per-module status and ``answered / total`` question counts.

    One round trip. Question totals come from a ``MATERIALIZED`` CTE so
    ``jsonb_array_length(questions)`` runs once per assessment (never once
    per candidate x module) and the question-bank JSONB never leaves
    Postgres. Answered counts are saved response rows (unique per question)
    whose payload is not JSON ``null``. ``packages.close_time`` and the DB
    clock ride along, so running-timer detection ignores app-node skew.

    Args:
        session: Async database session.
        candidates: Candidate rows (``id``, ``package_id``).
        close_times: Optional package id -> ``close_time`` override; defaults
            to the joined ``packages.close_time``.
        now: Optional clock override; defaults to the database ``now()``.

    Returns:
        A ``ModuleProgressIndex`` keyed by candidate id.
    """
    if not candidates:
        return ModuleProgressIndex()
    candidate_package = {c.id: c.package_id for c in candidates}
    stmt = module_progress_stmt(
        list(candidate_package), package_ids=set(candidate_package.values())
    )
    rows = (await session.execute(stmt)).all()
    return fold_module_rows(
        rows,
        candidate_package=candidate_package,
        close_times=close_times,
        now=now,
    )


def fold_module_rows(
    rows: Iterable[Any],
    *,
    candidate_package: dict[UUID, UUID],
    close_times: dict[UUID, datetime | None] | None = None,
    now: datetime | None = None,
) -> ModuleProgressIndex:
    """Turn flat ``(candidate, module)`` rows into a ``ModuleProgressIndex``.

    Args:
        rows: Rows shaped like ``load_module_progress``'s single query.
        candidate_package: Candidate id -> package id.
        close_times: Optional package deadline override.
        now: Optional clock override (else the rows' ``db_now``).

    Returns:
        The assembled index.
    """
    assessments: dict[UUID, Any] = {}
    progress_rows: list[Any] = []
    answered: dict[tuple[UUID, UUID], int] = {}
    closes: dict[UUID, datetime | None] = {}
    db_now: datetime | None = None
    for row in rows:
        assessments.setdefault(
            row.assessment_id,
            SimpleNamespace(
                id=row.assessment_id,
                package_id=row.package_id,
                title=row.title,
                position=row.position,
                total_questions=row.total_questions,
            ),
        )
        if row.status is not None:
            progress_rows.append(
                SimpleNamespace(
                    candidate_id=row.candidate_id,
                    assessment_id=row.assessment_id,
                    status=row.status,
                    expires_at=row.expires_at,
                    completed_at=row.completed_at,
                    overtime=row.overtime,
                )
            )
        if row.answered:
            answered[(row.candidate_id, row.assessment_id)] = int(row.answered)
        closes.setdefault(row.package_id, getattr(row, "close_time", None))
        db_now = db_now or _aware(getattr(row, "db_now", None))
    return build_module_progress(
        candidate_package=candidate_package,
        assessments=assessments.values(),
        progress_rows=progress_rows,
        answered=answered,
        close_times=close_times if close_times is not None else closes,
        now=now or db_now,
    )


def completed_module_count(modules: Iterable[ModuleProgress]) -> int:
    """Finalized modules (``completed`` + ``time_up``)."""
    return sum(1 for m in modules if m.status in ("completed", "time_up"))
