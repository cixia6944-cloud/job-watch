"""Job source abstractions and built-in source implementations."""

from __future__ import annotations

import abc
import json
import time
from pathlib import Path
from typing import Any, Callable, Mapping
from urllib.parse import urlsplit

from . import api
from .api import PAGE_SIZE, RETRIES, TIMEOUT_SECONDS, FetchError
from .model import Job, as_number


def _text(value: Any, fallback: str = "") -> str:
    if value is None:
        return fallback
    return str(value).strip()


def _optional_number(value: Any) -> float | None:
    return as_number(value)


def _optional_int(value: Any) -> int | None:
    number = as_number(value)
    if number is None or not number.is_integer():
        return None
    return int(number)


def _tuple_text(value: Any) -> tuple[str, ...]:
    if value is None:
        return ()
    if isinstance(value, str):
        parts: list[Any] = []
        text = value.strip()
        if text:
            for separator in ("、", ";", "；"):
                text = text.replace(separator, ",")
            parts = text.split(",")
    elif isinstance(value, (list, tuple, set)):
        parts = list(value)
    else:
        parts = [value]
    return tuple(
        text
        for item in parts
        if (text := _text(item))
    )


def paged_json_to_job(record: Mapping[str, Any]) -> Job:
    """Map one paged JSON record to the normalized :class:`Job` model."""

    job_id = _text(record.get("recruitmentId"))
    if not job_id:
        raise ValueError("paged JSON record has no recruitmentId")
    raw = dict(record)
    return Job(
        id=job_id,
        title=_text(record.get("recruitmentName")),
        status=_text(record.get("recruitmentStatus")),
        rate_min=_optional_number(record.get("hourlyRateMin")),
        rate_max=_optional_number(record.get("hourlyRateMax")),
        applicants=_optional_int(record.get("applicationCount")),
        devices=_tuple_text(record.get("workDevices")),
        tags=_tuple_text(record.get("domains")),
        raw=raw,
    )


def job_from_mapping(record: Mapping[str, Any]) -> Job:
    """Map a JSON record that already uses normalized field names."""

    job_id = _text(record.get("id"))
    if not job_id:
        raise ValueError("JSON job record has no usable id")
    return Job(
        id=job_id,
        title=_text(record.get("title")),
        status=_text(record.get("status")),
        rate_min=_optional_number(record.get("rate_min")),
        rate_max=_optional_number(record.get("rate_max")),
        currency=_text(record.get("currency")),
        applicants=_optional_int(record.get("applicants")),
        devices=_tuple_text(record.get("devices")),
        tags=_tuple_text(record.get("tags")),
        url=_text(record.get("url")) or None,
        raw=dict(record),
    )


class JobSource(abc.ABC):
    """A source of complete recruitment snapshots.

    ``fetch_all`` must return the complete current listing, not an incremental
    update. A partial fetch must raise :class:`FetchError`; returning a
    truncated list is not allowed. ``to_job`` is also used when replaying raw
    records from a snapshot.
    """

    name: str

    @abc.abstractmethod
    def fetch_all(self) -> list[Job]:
        """Return one complete, validated snapshot as normalized jobs."""

    @abc.abstractmethod
    def to_job(self, record: Mapping[str, Any]) -> Job:
        """Map one raw snapshot record to a normalized job."""


def _ensure_unique(jobs: list[Job], source_name: str) -> list[Job]:
    seen: set[str] = set()
    for job in jobs:
        if job.id in seen:
            raise FetchError(
                f"{source_name} returned duplicate id: {job.id}"
            )
        seen.add(job.id)
    return jobs


class PagedJsonSource(JobSource):
    """A paged JSON listing client behind the source contract."""

    name = "paged_json"

    def __init__(
        self,
        base_url: str,
        *,
        page_size: int = PAGE_SIZE,
        timeout: float = TIMEOUT_SECONDS,
        retries: int = RETRIES,
        opener: Callable[..., Any] | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        if not isinstance(base_url, str) or not base_url.strip():
            raise ValueError("base_url must be a non-empty string")
        value = base_url.strip()
        parsed = urlsplit(value)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            raise ValueError(
                "base_url must be an absolute http:// or https:// URL"
            )
        self.base_url = value
        self.page_size = page_size
        self.timeout = timeout
        self.retries = retries
        self.opener = opener
        self.sleep = sleep
        self.last_result: api.FetchResult | None = None

    def to_job(self, record: Mapping[str, Any]) -> Job:
        return paged_json_to_job(record)

    def fetch_all(self) -> list[Job]:
        result = api.fetch_all(
            base_url=self.base_url,
            page_size=self.page_size,
            timeout=self.timeout,
            retries=self.retries,
            opener=self.opener,
            sleep=self.sleep,
        )
        self.last_result = result
        jobs = [paged_json_to_job(record) for record in result.records]
        return _ensure_unique(jobs, self.name)


class JsonFileSource(JobSource):
    """Read normalized jobs from a JSON array or ``{"items": [...]}`` file."""

    name = "jsonfile"

    def __init__(self, path: str | Path) -> None:
        if not isinstance(path, (str, Path)) or not str(path).strip():
            raise ValueError("path must be a non-empty string or Path")
        self.path = Path(path)

    def to_job(self, record: Mapping[str, Any]) -> Job:
        return job_from_mapping(record)

    def fetch_all(self) -> list[Job]:
        try:
            text = self.path.read_text(encoding="utf-8-sig")
        except OSError as exc:
            raise FetchError(
                f"cannot read JSON source {self.path}: "
                f"{type(exc).__name__}"
            ) from None
        try:
            payload = json.loads(text)
        except json.JSONDecodeError as exc:
            raise FetchError(
                f"JSON source {self.path} is invalid: {exc.msg}"
            ) from None

        if isinstance(payload, list):
            items = payload
        elif (
            isinstance(payload, dict)
            and isinstance(payload.get("items"), list)
        ):
            items = payload["items"]
        else:
            raise FetchError(
                f"JSON source {self.path} must be an array or "
                'an object with an "items" array'
            )

        jobs: list[Job] = []
        for index, item in enumerate(items):
            if not isinstance(item, dict):
                raise FetchError(
                    f"JSON source {self.path} item {index} is not an object"
                )
            try:
                jobs.append(job_from_mapping(item))
            except ValueError as exc:
                raise FetchError(
                    f"JSON source {self.path} item {index}: {exc}"
                ) from None
        return _ensure_unique(jobs, self.name)


SOURCES: dict[str, type[JobSource]] = {
    PagedJsonSource.name: PagedJsonSource,
    JsonFileSource.name: JsonFileSource,
}


def get_source(name: str, **kwargs: Any) -> JobSource:
    """Instantiate a registered source, failing clearly for unknown names."""

    lookup = name.strip().casefold() if isinstance(name, str) else ""
    source_type = SOURCES.get(lookup)
    if source_type is None:
        available = ", ".join(sorted(SOURCES)) or "none"
        raise ValueError(
            f"unknown source {name!r}; available sources: {available}"
        )
    return source_type(**kwargs)


__all__ = [
    "FetchError",
    "JobSource",
    "JsonFileSource",
    "PagedJsonSource",
    "SOURCES",
    "get_source",
    "job_from_mapping",
    "paged_json_to_job",
]
