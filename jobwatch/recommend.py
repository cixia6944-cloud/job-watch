"""Opportunity filters applied to normalized jobs."""

from __future__ import annotations

import html
import re
from dataclasses import dataclass
from typing import Iterable, Sequence

from .changes import ChangeSet
from .model import Job, as_number


_TAG_RE = re.compile(r"<[^>]*>")


def plain_text(value: object) -> str:
    if value is None:
        return ""
    without_tags = _TAG_RE.sub(" ", str(value))
    return html.unescape(without_tags)


def has_pc(job: Job) -> bool:
    return any(
        device.strip().casefold() == "pc" for device in job.devices
    )


def matches_keywords(
    job: Job,
    keywords: Iterable[str],
    *,
    include_description: bool = True,
) -> bool:
    parts = [job.title, " ".join(job.tags)]
    if include_description:
        parts.append(plain_text(job.raw.get("description")))
    haystack = " ".join(parts).casefold()
    return any(keyword.casefold() in haystack for keyword in keywords)


def _competition_key(job: Job) -> tuple[object, ...]:
    return (
        job.applicants is None,
        job.applicants if job.applicants is not None else 0,
        -(job.rate_max if job.rate_max is not None else 0.0),
        job.title.casefold(),
        job.id,
    )


def _keyword_list(keywords: Iterable[str]) -> list[str]:
    return [
        keyword for keyword in keywords if isinstance(keyword, str) and keyword
    ]


def _passes_notification_filter(
    job: Job,
    keywords: Iterable[str],
    threshold: float,
) -> bool:
    if job.status != "RUNNING":
        return False
    if not has_pc(job):
        return False
    if job.rate_max is None or job.rate_max < threshold:
        return False
    return matches_keywords(
        job,
        keywords,
        include_description=False,
    )


def select_added_candidates(
    added: Iterable[Job],
    keywords: Iterable[str],
    threshold: float,
) -> list[Job]:
    """Pre-filter newly added jobs for the scoring/email pipeline.

    Unlike the report recommendation filter, the keyword match intentionally
    covers only the title and tags. Descriptions are written by recruiters and
    mentioning a skill there does not make the job a good fit.
    """

    keyword_list = _keyword_list(keywords)
    selected = [
        job
        for job in added
        if _passes_notification_filter(job, keyword_list, threshold)
    ]
    return sorted(selected, key=_competition_key)


@dataclass(frozen=True)
class NotificationCandidate:
    """A prefiltered job plus why it is eligible this run."""

    job: Job
    origin: str

    @property
    def id(self) -> str:
        return self.job.id


def select_notification_candidates(
    current_jobs: Sequence[Job],
    change: ChangeSet,
    keywords: Iterable[str],
    threshold: float,
) -> list[NotificationCandidate]:
    """Select added jobs and jobs that just returned to RUNNING."""

    current_by_id = {job.id: job for job in current_jobs}
    keyword_list = _keyword_list(keywords)
    selected: list[NotificationCandidate] = []
    seen: set[str] = set()

    for added in change.added:
        if added.id in seen:
            continue
        seen.add(added.id)
        current = current_by_id.get(added.id)
        if current is None:
            continue
        if _passes_notification_filter(current, keyword_list, threshold):
            selected.append(NotificationCandidate(current, "new"))

    for status_change in change.status_changed:
        if status_change.to_status != "RUNNING":
            continue
        if status_change.id in seen:
            continue
        seen.add(status_change.id)
        current = current_by_id.get(status_change.id)
        if current is None:
            continue
        if _passes_notification_filter(current, keyword_list, threshold):
            selected.append(NotificationCandidate(current, "revived"))

    return sorted(selected, key=lambda item: _competition_key(item.job))


def _digest_key(job: Job) -> tuple[object, ...]:
    return (
        job.applicants if job.applicants is not None else 0,
        -(job.rate_max if job.rate_max is not None else 0.0),
        job.title.casefold(),
        job.id,
    )


def select_digest_candidates(
    jobs: Iterable[Job],
    min_rate: float,
    max_applicants: float,
) -> list[Job]:
    """Select low-competition PC jobs for the daily digest."""

    selected: list[Job] = []
    for job in jobs:
        if job.status != "RUNNING":
            continue
        if not has_pc(job):
            continue
        if job.rate_max is None or job.rate_max < min_rate:
            continue
        if job.applicants is None or job.applicants >= max_applicants:
            continue
        selected.append(job)
    return sorted(selected, key=_digest_key)


def select_recommendations(
    current_jobs: Sequence[Job],
    change: ChangeSet,
    keywords: Iterable[str],
    threshold: float,
) -> list[Job]:
    current_by_id = {job.id: job for job in current_jobs}
    candidates: dict[str, Job] = {}

    for added in change.added:
        candidates[added.id] = current_by_id.get(added.id, added)

    for status_change in change.status_changed:
        if status_change.to_status != "RUNNING":
            continue
        current = current_by_id.get(status_change.id)
        if current is not None:
            candidates[status_change.id] = current

    keyword_list = _keyword_list(keywords)
    selected: list[Job] = []
    for job in candidates.values():
        if job.status != "RUNNING":
            continue
        if not has_pc(job):
            continue
        if job.rate_max is None or job.rate_max < threshold:
            continue
        if not matches_keywords(job, keyword_list):
            continue
        selected.append(job)

    return sorted(selected, key=_competition_key)


__all__ = [
    "NotificationCandidate",
    "as_number",
    "has_pc",
    "matches_keywords",
    "plain_text",
    "select_added_candidates",
    "select_digest_candidates",
    "select_notification_candidates",
    "select_recommendations",
]
