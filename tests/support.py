"""Shared deterministic fixtures for the offline test suite."""

from __future__ import annotations

from datetime import datetime, timezone

from jobwatch.changes import ChangeSet, StatusChange
from jobwatch.model import Job


RUN_AT = datetime(2026, 11, 28, 14, 0, tzinfo=timezone.utc)


def job(
    job_id: str,
    name: str = "数据标注项目",
    *,
    status: str = "RUNNING",
    rate_min: float = 20.0,
    rate_max: float | None = 30.0,
    applications: int | None = 1,
    devices: tuple[str, ...] = ("PC",),
    tags: tuple[str, ...] = ("数据标注",),
    description: str = "",
    project: str | None = None,
    item_type: str = "TEXT",
    extra_raw: dict | None = None,
) -> Job:
    raw = {
        "id": job_id,
        "title": name,
        "status": status,
        "rate_min": rate_min,
        "rate_max": rate_max,
        "applicants": applications,
        "devices": list(devices),
        "tags": list(tags),
        "projectDisplayId": project or "A" + job_id,
        "itemType": item_type,
        "description": description,
    }
    if extra_raw:
        raw.update(extra_raw)
    return Job(
        id=job_id,
        title=name,
        status=status,
        rate_min=rate_min,
        rate_max=rate_max,
        applicants=applications,
        devices=devices,
        tags=tags,
        raw=raw,
    )


def change(
    *,
    added: tuple[Job, ...] = (),
    gone: tuple[Job, ...] = (),
    status_changed: tuple[StatusChange, ...] = (),
    total: int | None = None,
    run_at: datetime = RUN_AT,
) -> ChangeSet:
    return ChangeSet(
        run_at=run_at,
        added=added,
        gone=gone,
        status_changed=status_changed,
        total=total if total is not None else len(added),
    )
