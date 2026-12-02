"""Deterministic, offline pseudo-scorer."""

from __future__ import annotations

from typing import Sequence

from ..model import Job, number_text
from ..scoring import Score, Scorer


class NoneScorer(Scorer):
    """Rank by applicants ascending, then rate_max descending.

    For ``n > 1`` candidates, the candidate at zero-based rank ``r`` receives
    ``round(10 * (n - 1 - r) / (n - 1))`` stars. A single candidate receives
    10 stars. Missing applicant counts sort after known counts; missing rates
    sort after known rates. Ties are broken by title and id.

    This formula is intentionally simple and deterministic: it proves the full
    collect -> score -> notify path without a network call, API key, or LLM.
    """

    name = "none"

    def score(self, candidates: Sequence[Job]) -> dict[str, Score]:
        if not candidates:
            return {}
        ordered = sorted(candidates, key=self._rank_key)
        count = len(ordered)
        scores: dict[str, Score] = {}
        for rank, job in enumerate(ordered):
            if count == 1:
                stars = 10
            else:
                stars = round(10 * (count - 1 - rank) / (count - 1))
            applicants = (
                str(job.applicants) if job.applicants is not None else "—"
            )
            rate = (
                number_text(job.rate_max)
                if job.rate_max is not None
                else "—"
            )
            reason = (
                f"规则分：申请{applicants}人，"
                f"时薪上限{rate}（第{rank + 1}/{count}）"
            )
            if len(reason) > 40:
                reason = reason[:39] + "…"
            scores[job.id] = Score(stars=stars, reason=reason)
        return scores

    @staticmethod
    def _rank_key(job: Job) -> tuple[object, ...]:
        return (
            job.applicants is None,
            job.applicants if job.applicants is not None else 0,
            job.rate_max is None,
            -(job.rate_max if job.rate_max is not None else 0.0),
            job.title.casefold(),
            job.id,
        )


__all__ = ["NoneScorer"]
