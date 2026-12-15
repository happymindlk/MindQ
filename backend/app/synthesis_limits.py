"""Report-synthesis budget constants.

Kept dependency-free so ``app.exceptions`` and ``app.services.jd_scoring`` can
both import it without an import cycle.
"""
from __future__ import annotations

# Hard lifetime cap on report-synthesis runs per candidate (cost-drain guard).
# Only runs that got at least one completion back from the provider count;
# runs that never reached it are refunded (see ``JdScoringService``).
MAX_CANDIDATE_SYNTHESIS_ATTEMPTS = 5
