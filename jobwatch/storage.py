"""Snapshot storage, readable CSV export, and retention cleanup."""

from __future__ import annotations

import csv
import io
import json
import os
import re
import tempfile
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Sequence

from .model import Job, record_for_json
from .sources import job_from_mapping


SNAPSHOT_NAME_RE = re.compile(r"^\d{8}T\d{6}_\d{6}Z\.json$")
CSV_COLUMNS = [
    "id",
    "title",
    "status",
    "rate_min",
    "rate_max",
    "currency",
    "applicants",
    "devices",
    "tags",
    "url",
]
JobLoader = Callable[[Mapping[str, Any]], Job]


class SnapshotError(RuntimeError):
    """Raised when an existing snapshot cannot be trusted."""


@dataclass(frozen=True)
class Snapshot:
    path: Path
    jobs: tuple[Job, ...]

    @property
    def records(self) -> list[dict[str, Any]]:
        """Raw records retained for the historical snapshot contract."""

        return [record_for_json(job) for job in self.jobs]


def _atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = tempfile.NamedTemporaryFile(
        mode="wb",
        dir=path.parent,
        prefix=f".{path.name}.",
        suffix=".tmp",
        delete=False,
    )
    temp_path = Path(handle.name)
    try:
        with handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_path, path)
    except Exception:
        try:
            temp_path.unlink()
        except FileNotFoundError:
            pass
        raise


def write_json(path: Path, payload: Any) -> None:
    serialized = (
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    ).encode("utf-8")
    _atomic_write(path, serialized)


def write_text(path: Path, text: str, encoding: str = "utf-8") -> None:
    _atomic_write(path, text.encode(encoding))


def _snapshot_paths(snapshot_dir: Path) -> list[Path]:
    if not snapshot_dir.exists():
        return []
    return sorted(
        (
            path
            for path in snapshot_dir.iterdir()
            if path.is_file() and SNAPSHOT_NAME_RE.match(path.name)
        ),
        key=lambda path: path.name,
    )


def latest_snapshot(
    snapshot_dir: Path,
    load_job: JobLoader | None = None,
) -> Snapshot | None:
    """Load the newest raw snapshot through ``load_job`` into normalized jobs."""

    paths = _snapshot_paths(snapshot_dir)
    if not paths:
        return None

    path = paths[-1]
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise SnapshotError(f"cannot read latest snapshot {path}: {exc}") from exc

    if not isinstance(payload, list):
        raise SnapshotError(f"latest snapshot {path} is not a results array")

    loader = load_job or job_from_mapping
    jobs: list[Job] = []
    seen: set[str] = set()
    for index, record in enumerate(payload):
        if not isinstance(record, dict):
            raise SnapshotError(
                f"latest snapshot {path} record {index} is not an object"
            )
        try:
            job = loader(record)
        except (TypeError, ValueError) as exc:
            raise SnapshotError(
                f"latest snapshot {path} record {index}: {exc}"
            ) from None
        if job.id in seen:
            raise SnapshotError(
                f"latest snapshot {path} contains duplicate id {job.id}"
            )
        seen.add(job.id)
        jobs.append(job)
    return Snapshot(path=path, jobs=tuple(jobs))


def _join_values(value: Iterable[str]) -> str:
    return "; ".join(str(item) for item in value)


def render_csv(jobs: Iterable[Job]) -> str:
    buffer = io.StringIO(newline="")
    writer = csv.DictWriter(
        buffer,
        fieldnames=CSV_COLUMNS,
        extrasaction="ignore",
        lineterminator="\n",
    )
    writer.writeheader()
    for job in jobs:
        writer.writerow(
            {
                "id": job.id,
                "title": job.title,
                "status": job.status,
                "rate_min": "" if job.rate_min is None else job.rate_min,
                "rate_max": "" if job.rate_max is None else job.rate_max,
                "currency": job.currency,
                "applicants": (
                    "" if job.applicants is None else job.applicants
                ),
                "devices": _join_values(job.devices),
                "tags": _join_values(job.tags),
                "url": job.url or "",
            }
        )
    return buffer.getvalue()


def write_snapshot(
    output_dir: Path,
    jobs: Sequence[Job],
    run_at: datetime,
    retention: int,
) -> Path:
    if retention < 1:
        raise ValueError("snapshot retention must be at least 1")

    snapshot_dir = output_dir / "snapshots"
    snapshot_dir.mkdir(parents=True, exist_ok=True)
    stamp = run_at.strftime("%Y%m%dT%H%M%S_%fZ")
    path = snapshot_dir / f"{stamp}.json"
    write_json(path, [record_for_json(job) for job in jobs])

    csv_text = render_csv(jobs)
    write_text(output_dir / "latest.csv", "\ufeff" + csv_text)

    paths = _snapshot_paths(snapshot_dir)
    for old_path in paths[:-retention]:
        old_path.unlink()
    return path


__all__ = [
    "CSV_COLUMNS",
    "JobLoader",
    "SNAPSHOT_NAME_RE",
    "Snapshot",
    "SnapshotError",
    "latest_snapshot",
    "render_csv",
    "write_json",
    "write_snapshot",
    "write_text",
]
