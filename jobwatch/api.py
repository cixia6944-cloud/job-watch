"""Anonymous paged fetch client for the recruitment listing."""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from typing import Any, Callable
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen


PAGE_SIZE = 100
TIMEOUT_SECONDS = 30.0
RETRIES = 2


class FetchError(RuntimeError):
    """Raised when any part of the listing cannot be fetched completely."""


def _normalize_base_url(base_url: str) -> str:
    """Return an absolute http(s) base URL or raise ``FetchError``."""

    if not isinstance(base_url, str) or not base_url.strip():
        raise FetchError("base_url is required")
    value = base_url.strip()
    parsed = urlsplit(value)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise FetchError(
            "base_url must be an absolute http:// or https:// URL"
        )
    return value


@dataclass(frozen=True)
class FetchResult:
    records: list[dict[str, Any]]
    total_elements: int
    total_pages: int


@dataclass(frozen=True)
class _Page:
    records: list[dict[str, Any]]
    total_elements: int
    total_pages: int


def _as_non_negative_int(value: Any, field: str, page_num: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise FetchError(
            f"page {page_num} returned an invalid {field}: {value!r}"
        )
    return value


def _validate_record(record: Any, page_num: int, index: int) -> dict[str, Any]:
    if not isinstance(record, dict):
        raise FetchError(
            f"page {page_num} record {index} is not a JSON object"
        )
    recruitment_id = record.get("recruitmentId")
    if not isinstance(recruitment_id, str) or not recruitment_id.strip():
        raise FetchError(
            f"page {page_num} record {index} has no usable recruitmentId"
        )
    return record


def _decode_page(raw: bytes, page_num: int) -> _Page:
    try:
        payload = json.loads(raw.decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise FetchError(f"page {page_num} returned invalid JSON: {exc}") from exc

    if not isinstance(payload, dict):
        raise FetchError(f"page {page_num} returned a non-object response")

    status = payload.get("status", 200)
    if status not in (200, "200"):
        message = payload.get("message") or "unknown server error"
        raise FetchError(
            f"page {page_num} returned application status {status!r}: {message}"
        )

    data = payload.get("data")
    if not isinstance(data, dict):
        raise FetchError(f"page {page_num} has no data object")

    raw_records = data.get("results")
    if not isinstance(raw_records, list):
        raise FetchError(f"page {page_num} has no results array")

    records = [
        _validate_record(record, page_num, index)
        for index, record in enumerate(raw_records)
    ]
    total_elements = _as_non_negative_int(
        data.get("totalElements"), "totalElements", page_num
    )
    total_pages = _as_non_negative_int(
        data.get("totalPages"), "totalPages", page_num
    )
    if total_pages == 0 and records:
        raise FetchError(
            f"page {page_num} returned records but totalPages is zero"
        )
    return _Page(records, total_elements, total_pages)


def _read_page(
    page_num: int,
    *,
    base_url: str,
    page_size: int,
    timeout: float,
    opener: Callable[..., Any],
) -> _Page:
    base_url = _normalize_base_url(base_url)
    body = json.dumps(
        {"pageIndex": page_num - 1, "pageSize": page_size},
        ensure_ascii=False,
    ).encode("utf-8")
    request = Request(
        base_url,
        data=body,
        headers={
            "Accept": "application/json",
            "Content-Type": "application/json",
            "User-Agent": "jobwatch/1.0",
        },
        method="POST",
    )

    try:
        with opener(request, timeout=timeout) as response:
            raw = response.read()
    except HTTPError as exc:
        try:
            detail = exc.read(500).decode("utf-8", errors="replace")
        except Exception:
            detail = ""
        suffix = f": {detail}" if detail else ""
        raise FetchError(f"page {page_num} returned HTTP {exc.code}{suffix}") from exc
    except (URLError, TimeoutError, OSError) as exc:
        raise FetchError(f"page {page_num} request failed: {exc}") from exc

    return _decode_page(raw, page_num)


def fetch_all(
    base_url: str,
    *,
    page_size: int = PAGE_SIZE,
    timeout: float = TIMEOUT_SECONDS,
    retries: int = RETRIES,
    opener: Callable[..., Any] | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> FetchResult:
    """Fetch every page, retrying each failed page twice by default.

    Page numbers in errors are one-based; the service receives pageIndex values
    starting at zero.
    A page that still fails after its retries aborts the whole run.
    """

    base_url = _normalize_base_url(base_url)
    if page_size < 1:
        raise ValueError("page_size must be at least 1")
    if retries < 0:
        raise ValueError("retries cannot be negative")

    open_url = opener or urlopen
    records: list[dict[str, Any]] = []
    total_elements: int | None = None
    total_pages: int | None = None
    page_num = 1

    while True:
        last_error: FetchError | None = None
        page: _Page | None = None
        for attempt in range(retries + 1):
            try:
                page = _read_page(
                    page_num,
                    base_url=base_url,
                    page_size=page_size,
                    timeout=timeout,
                    opener=open_url,
                )
                break
            except FetchError as exc:
                last_error = exc
                if attempt < retries:
                    sleep(min(2**attempt, 4))

        if page is None:
            assert last_error is not None
            raise FetchError(
                f"page {page_num} failed after {retries + 1} attempts: "
                f"{last_error}"
            ) from last_error

        if total_elements is None:
            total_elements = page.total_elements
            total_pages = page.total_pages
        elif (
            page.total_elements != total_elements
            or page.total_pages != total_pages
        ):
            raise FetchError(
                "pagination metadata changed during the run: "
                f"expected totalElements={total_elements}, "
                f"totalPages={total_pages}; page {page_num} returned "
                f"totalElements={page.total_elements}, "
                f"totalPages={page.total_pages}"
            )

        records.extend(page.records)
        assert total_pages is not None
        if page_num >= total_pages:
            break
        page_num += 1

    assert total_elements is not None
    assert total_pages is not None

    seen: set[str] = set()
    for record in records:
        recruitment_id = record["recruitmentId"]
        if recruitment_id in seen:
            raise FetchError(
                f"duplicate recruitmentId across pages: {recruitment_id}"
            )
        seen.add(recruitment_id)

    if len(records) != total_elements:
        raise FetchError(
            f"fetched {len(records)} records but the API declared "
            f"totalElements={total_elements}; refusing a partial snapshot"
        )

    return FetchResult(
        records=records,
        total_elements=total_elements,
        total_pages=total_pages,
    )
