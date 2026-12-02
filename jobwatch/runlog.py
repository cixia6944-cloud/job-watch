"""Append one credential-free line per monitor run."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable

from .scoring import ScoredCandidate, format_scores


def _clean(value: object, limit: int = 300) -> str:
    text = " ".join(str(value).replace("\x00", " ").split())
    if len(text) > limit:
        text = text[: limit - 1] + "…"
    return text or "-"


def _utc_text(value: datetime) -> str:
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def append_run_log(
    path: Path,
    *,
    run_at: datetime,
    total: int | str,
    added: int | str,
    candidates: int | str,
    scores: Iterable[ScoredCandidate],
    sent: bool,
    error: str = "",
    revived: int | str = 0,
    digest: str = "skip",
) -> None:
    score_text = format_scores(scores)
    line = " ".join(
        [
            _utc_text(run_at),
            f"total={_clean(total)}",
            f"added={_clean(added)}",
            f"candidates={_clean(candidates)}",
            f"scores={_clean(score_text)}",
            f"sent={'yes' if sent else 'no'}",
            f"error={_clean(error)}",
            f"revived={_clean(revived)}",
            f"digest={_clean(digest)}",
        ]
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8", newline="\n") as handle:
        handle.write(line + "\n")


__all__ = ["append_run_log"]
