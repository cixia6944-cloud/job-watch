"""Normalized job model shared by collection, scoring, and notification."""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Iterable, Mapping


DEFAULT_DISPLAY_NAME = "招聘监控"


@dataclass(frozen=True)
class Job:
    """A site-neutral recruitment listing."""

    id: str
    title: str
    status: str = ""
    rate_min: float | None = None
    rate_max: float | None = None
    currency: str = ""
    applicants: int | None = None
    devices: tuple[str, ...] = ()
    tags: tuple[str, ...] = ()
    url: str | None = None
    raw: Mapping[str, Any] = field(default_factory=dict)


def as_number(value: Any) -> float | None:
    """Return a finite float, or ``None`` for booleans and unusable values."""

    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number):
        return None
    return number


def number_text(value: float | None) -> str:
    """Render a number without a trailing ``.0`` or unnecessary decimals."""

    number = as_number(value)
    if number is None:
        return "—"
    if number.is_integer():
        return str(int(number))
    return f"{number:.2f}".rstrip("0").rstrip(".")


def rate_text(job: Job) -> str:
    """Render a job's hourly range in the form used by prompts and stdout."""

    low = job.rate_min
    high = job.rate_max
    if low is None and high is None:
        return "—"
    if low is None:
        return f"≤{number_text(high)}/时"
    if high is None:
        return f"≥{number_text(low)}/时"
    return f"{number_text(low)}-{number_text(high)}/时"


def list_text(
    values: Iterable[str] | str | None,
    separator: str = ",",
) -> str:
    """Render a string or iterable as a non-empty, one-line list."""

    if values is None:
        return "—"
    if isinstance(values, str):
        items = [values.strip()] if values.strip() else []
    else:
        items = [str(value).strip() for value in values if value not in (None, "")]
    return separator.join(item for item in items if item) or "—"


def record_for_json(job: Job) -> dict[str, Any]:
    """Return the raw record for snapshots, falling back to normalized fields."""

    if job.raw:
        return dict(job.raw)
    return {
        "id": job.id,
        "title": job.title,
        "status": job.status,
        "rate_min": job.rate_min,
        "rate_max": job.rate_max,
        "currency": job.currency,
        "applicants": job.applicants,
        "devices": list(job.devices),
        "tags": list(job.tags),
        "url": job.url,
    }


__all__ = [
    "Job",
    "as_number",
    "list_text",
    "number_text",
    "rate_text",
    "record_for_json",
]
