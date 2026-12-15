"""Scorer abstractions and the strict prompt/response parser."""

from __future__ import annotations

import abc
import json
from dataclasses import dataclass
from typing import Callable, Iterable, Mapping, Sequence

from .model import Job, as_number
from .prompt import DEFAULT_PROFILE, OUTPUT_RULES, build_prompt


SCORING_PROFILE = DEFAULT_PROFILE
MAX_REASON_CHARS = 40
AgentCallable = Callable[[str], str]


class ScoreError(RuntimeError):
    """Raised when the scorer cannot produce usable scores."""


class ScoreParseError(ScoreError):
    """Raised when a scorer reply is not a valid score array."""


@dataclass(frozen=True)
class Score:
    stars: int
    reason: str


@dataclass(frozen=True)
class ScoredCandidate:
    job: Job
    stars: int
    reason: str
    origin: str = "new"

    @property
    def id(self) -> str:
        return self.job.id

    @property
    def recruitment_id(self) -> str:
        """Compatibility alias for callers migrating to ``id``."""

        return self.job.id

    @property
    def record(self) -> Mapping[str, object]:
        """Compatibility alias exposing the original record read-only."""

        return self.job.raw


class Scorer(abc.ABC):
    """Score a batch of normalized jobs by stable ``Job.id``."""

    name: str

    @abc.abstractmethod
    def score(self, candidates: Sequence[Job]) -> dict[str, Score]:
        """Return one score per candidate, keyed by candidate id."""


class PromptScorer(Scorer, abc.ABC):
    """Build one prompt, call a concrete backend, parse, and retry once."""

    def __init__(
        self,
        profile_text: str = DEFAULT_PROFILE,
        *,
        retries: int = 1,
        output_rules: str = OUTPUT_RULES,
    ) -> None:
        if retries < 0:
            raise ValueError("retries cannot be negative")
        self.profile_text = profile_text
        self.retries = retries
        self.output_rules = output_rules

    @abc.abstractmethod
    def complete(self, prompt: str) -> str:
        """Return the backend's raw text response to one prompt."""

    def score(self, candidates: Sequence[Job]) -> dict[str, Score]:
        if not candidates:
            return {}
        expected_ids = [job.id for job in candidates]
        if len(set(expected_ids)) != len(expected_ids):
            raise ValueError("candidates contain duplicate id values")

        prompt = build_prompt(
            self.profile_text,
            candidates,
            output_rules=self.output_rules,
        )
        last_error: ScoreParseError | None = None
        for _ in range(self.retries + 1):
            try:
                reply = self.complete(prompt)
            except ScoreError:
                raise
            except Exception as exc:
                raise ScoreError(
                    f"scorer call failed: {type(exc).__name__}"
                ) from None
            try:
                return parse_scores(reply, expected_ids)
            except ScoreParseError as exc:
                last_error = exc

        assert last_error is not None
        raise ScoreError(
            f"could not parse scorer output after {self.retries + 1} "
            f"attempts: {last_error}"
        )


class CallablePromptScorer(PromptScorer):
    """Wrap a prompt-to-text callable in the :class:`Scorer` contract."""

    name = "callable"

    def __init__(
        self,
        caller: AgentCallable,
        profile_text: str = DEFAULT_PROFILE,
        *,
        retries: int = 1,
    ) -> None:
        super().__init__(profile_text, retries=retries)
        self._caller = caller

    def complete(self, prompt: str) -> str:
        return self._caller(prompt)


def _normalise_reason(value: object) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ScoreParseError("score item has no usable reason")
    reason = " ".join(value.split())
    if len(reason) > MAX_REASON_CHARS:
        reason = reason[: MAX_REASON_CHARS - 1] + "…"
    return reason


def parse_scores(
    reply: str,
    expected_ids: Iterable[str] | None = None,
) -> dict[str, Score]:
    """Parse the first ``[`` to the last ``]`` and validate every field."""

    if not isinstance(reply, str):
        raise ScoreParseError("scorer reply is not text")
    start = reply.find("[")
    end = reply.rfind("]")
    if start < 0 or end <= start:
        raise ScoreParseError("scorer reply has no JSON array")
    try:
        payload = json.loads(reply[start : end + 1])
    except json.JSONDecodeError as exc:
        raise ScoreParseError(
            f"scorer reply is not valid JSON: {exc.msg}"
        ) from None
    if not isinstance(payload, list):
        raise ScoreParseError("scorer reply is not a JSON array")

    scores: dict[str, Score] = {}
    for index, item in enumerate(payload):
        if not isinstance(item, dict):
            raise ScoreParseError(f"score item {index} is not an object")
        raw_id = item.get("id")
        raw_legacy_id = item.get("recruitmentId")
        if raw_id is not None and not isinstance(raw_id, str):
            raise ScoreParseError(
                f"score item {index} has a non-string id"
            )
        if raw_legacy_id is not None and not isinstance(
            raw_legacy_id, str
        ):
            raise ScoreParseError(
                f"score item {index} has a non-string recruitmentId"
            )
        id_text = raw_id.strip() if isinstance(raw_id, str) else ""
        legacy_text = (
            raw_legacy_id.strip()
            if isinstance(raw_legacy_id, str)
            else ""
        )
        if id_text and legacy_text and id_text != legacy_text:
            raise ScoreParseError(
                f"score item {index} has conflicting id and "
                "recruitmentId"
            )
        job_id = id_text or legacy_text
        if not job_id:
            raise ScoreParseError(f"score item {index} has no usable id")
        if job_id in scores:
            raise ScoreParseError(f"score item {index} repeats id")
        stars = item.get("stars")
        if isinstance(stars, bool) or not isinstance(stars, int):
            raise ScoreParseError(
                f"score item {index} has a non-integer stars value"
            )
        if stars < 0 or stars > 10:
            raise ScoreParseError(
                f"score item {index} has stars outside 0-10"
            )
        scores[job_id] = Score(
            stars=stars,
            reason=_normalise_reason(item.get("reason")),
        )

    if expected_ids is not None:
        expected = {
            str(value).strip()
            for value in expected_ids
            if str(value).strip()
        }
        missing = expected - set(scores)
        if missing:
            raise ScoreParseError(
                f"scorer reply is missing {len(missing)} candidate(s)"
            )
    return scores


def materialize_scores(
    candidates: Sequence[Job],
    scores: Mapping[str, Score],
    origins: Mapping[str, str] | None = None,
) -> list[ScoredCandidate]:
    """Attach scores to jobs in candidate order."""

    origin_by_id = origins or {}
    missing = [job.id for job in candidates if job.id not in scores]
    if missing:
        raise ScoreError(
            f"scorer did not return scores for {len(missing)} candidate(s)"
        )
    return [
        ScoredCandidate(
            job=job,
            stars=scores[job.id].stars,
            reason=scores[job.id].reason,
            origin=origin_by_id.get(job.id, "new"),
        )
        for job in candidates
    ]


def score_candidates(
    candidates: Sequence[Job],
    agent: AgentCallable,
    *,
    retries: int = 1,
    origins: Mapping[str, str] | None = None,
    profile_text: str = DEFAULT_PROFILE,
) -> list[ScoredCandidate]:
    """Compatibility helper for tests and callable-based integrations."""

    if not candidates:
        return []
    scorer = CallablePromptScorer(
        agent,
        profile_text=profile_text,
        retries=retries,
    )
    return materialize_scores(
        candidates,
        scorer.score(candidates),
        origins=origins,
    )


def _scored_key(item: ScoredCandidate) -> tuple[object, ...]:
    job = item.job
    return (
        -item.stars,
        job.applicants is None,
        job.applicants if job.applicants is not None else 0,
        -(job.rate_max if job.rate_max is not None else 0.0),
        job.title.casefold(),
        job.id,
    )


def filter_high_stars(
    scored: Iterable[ScoredCandidate],
    min_stars: int,
) -> list[ScoredCandidate]:
    if not isinstance(min_stars, int) or isinstance(min_stars, bool):
        raise ValueError("min_stars must be an integer")
    if min_stars < 0 or min_stars > 10:
        raise ValueError("min_stars must be between 0 and 10")
    return sorted(
        (item for item in scored if item.stars >= min_stars),
        key=_scored_key,
    )


def format_scores(scored: Iterable[ScoredCandidate]) -> str:
    items = [f"{item.id}:{item.stars}" for item in scored]
    return ",".join(items) if items else "-"


def build_scoring_prompt(candidates: Sequence[Job]) -> str:
    """Compatibility wrapper using the built-in profile."""

    return build_prompt(DEFAULT_PROFILE, candidates)


__all__ = [
    "AgentCallable",
    "CallablePromptScorer",
    "MAX_REASON_CHARS",
    "OUTPUT_RULES",
    "PromptScorer",
    "SCORING_PROFILE",
    "Score",
    "ScoreError",
    "ScoreParseError",
    "ScoredCandidate",
    "Scorer",
    "build_scoring_prompt",
    "filter_high_stars",
    "format_scores",
    "materialize_scores",
    "parse_scores",
    "score_candidates",
]
