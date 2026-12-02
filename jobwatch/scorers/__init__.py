"""Built-in scorer registry."""

from __future__ import annotations

from typing import Any

from ..scoring import Scorer
from .alma import AlmaScorer
from .none import NoneScorer
from .openai import OpenAIScorer


SCORERS: dict[str, type[Scorer]] = {
    AlmaScorer.name: AlmaScorer,
    NoneScorer.name: NoneScorer,
    OpenAIScorer.name: OpenAIScorer,
}


def get_scorer(name: str, **kwargs: Any) -> Scorer:
    """Instantiate a registered scorer, failing clearly for unknown names."""

    lookup = name.strip().casefold() if isinstance(name, str) else ""
    scorer_type = SCORERS.get(lookup)
    if scorer_type is None:
        available = ", ".join(sorted(SCORERS)) or "none"
        raise ValueError(
            f"unknown scorer {name!r}; available scorers: {available}"
        )
    return scorer_type(**kwargs)


__all__ = [
    "AlmaScorer",
    "NoneScorer",
    "OpenAIScorer",
    "SCORERS",
    "get_scorer",
]
