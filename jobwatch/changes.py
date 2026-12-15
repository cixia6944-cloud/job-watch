"""Compare two complete snapshots by normalized job id."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Sequence

from .model import Job, record_for_json


def _iso_utc(value: datetime) -> str:
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


@dataclass(frozen=True)
class StatusChange:
    id: str
    name: str
    from_status: str
    to_status: str


@dataclass(frozen=True)
class ChangeSet:
    run_at: datetime
    added: tuple[Job, ...]
    gone: tuple[Job, ...]
    status_changed: tuple[StatusChange, ...]
    total: int

    def as_dict(self) -> dict[str, Any]:
        """Serialize in the historical change-JSON shape."""

        return {
            "runAt": _iso_utc(self.run_at),
            "added": [record_for_json(job) for job in self.added],
            "gone": [record_for_json(job) for job in self.gone],
            "statusChanged": [
                {
                    "id": item.id,
                    "name": item.name,
                    "from": item.from_status,
                    "to": item.to_status,
                }
                for item in self.status_changed
            ],
            "total": self.total,
        }


def _index(jobs: Sequence[Job]) -> dict[str, Job]:
    indexed: dict[str, Job] = {}
    for job in jobs:
        if job.id in indexed:
            raise ValueError(f"duplicate id: {job.id}")
        indexed[job.id] = job
    return indexed


def build_changes(
    previous: Sequence[Job],
    current: Sequence[Job],
    run_at: datetime,
) -> ChangeSet:
    previous_by_id = _index(previous)
    current_by_id = _index(current)

    added = tuple(
        job for job in current if job.id not in previous_by_id
    )
    gone = tuple(
        job for job in previous if job.id not in current_by_id
    )

    status_changed: list[StatusChange] = []
    for job in current:
        old_job = previous_by_id.get(job.id)
        if old_job is None:
            continue
        if old_job.status != job.status:
            status_changed.append(
                StatusChange(
                    id=job.id,
                    name=job.title,
                    from_status=old_job.status,
                    to_status=job.status,
                )
            )

    return ChangeSet(
        run_at=run_at,
        added=added,
        gone=gone,
        status_changed=tuple(status_changed),
        total=len(current),
    )


__all__ = ["ChangeSet", "StatusChange", "build_changes"]
