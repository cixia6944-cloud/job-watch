"""Command-line orchestration for jobwatch."""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from email.message import EmailMessage
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence
from urllib.parse import urlsplit

from .api import FetchError, FetchResult
from .changes import ChangeSet, build_changes
from .mailer import MailError, build_digest_email, build_email, plain_body
from .model import DEFAULT_DISPLAY_NAME, Job, rate_text
from .notify import Notifier, get_notifier
from .prompt import load_profile
from .recommend import (
    select_digest_candidates,
    select_notification_candidates,
    select_recommendations,
)
from .report import render_report
from .runlog import append_run_log
from .scoring import (
    CallablePromptScorer,
    ScoreError,
    ScoredCandidate,
    Scorer,
    filter_high_stars,
    materialize_scores,
)
from .scorers import get_scorer
from .sources import (
    JobSource,
    get_source,
    job_from_mapping,
)
from .storage import (
    SnapshotError,
    latest_snapshot,
    write_json,
    write_snapshot,
    write_text,
)


BASE_DIR = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG = BASE_DIR / "config.json"
DEFAULT_OUT_DIR = BASE_DIR / "data"
DEFAULT_REPORT_PATH = BASE_DIR / "report.html"
SANITY_RATIO = 0.5
BASE_URL_ENV = "JOBWATCH_BASE_URL"
DIGEST_STATE_KEY = "last_digest_date"


class ConfigError(RuntimeError):
    """Raised when config.json is missing or invalid."""


@dataclass(frozen=True)
class DigestConfig:
    enabled: bool = True
    min_rate: float = 50.0
    max_applicants: float = 100.0


@dataclass(frozen=True)
class EmailConfig:
    credentials_path: Path | None = None


@dataclass(frozen=True)
class ScoringConfig:
    type: str = "none"
    profile_path: Path | None = None
    min_stars: int = 7
    base_url: str | None = None
    model: str | None = None
    timeout: float = 60.0
    retries: int = 1


@dataclass(frozen=True)
class Config:
    keywords: tuple[str, ...]
    default_threshold: float
    snapshot_retention: int
    display_name: str = DEFAULT_DISPLAY_NAME
    source_type: str = "paged_json"
    source_base_url: str = ""
    source_path: Path | None = None
    source_options: Mapping[str, Any] = field(default_factory=dict)
    notify_channel: str = "email"
    notify_email: EmailConfig = field(default_factory=EmailConfig)
    digest: DigestConfig = field(default_factory=DigestConfig)
    scoring: ScoringConfig = field(default_factory=ScoringConfig)
    output_dir: Path | None = None


def _relative_path(value: str, config_path: Path) -> Path:
    path = Path(value).expanduser()
    if not path.is_absolute():
        path = config_path.parent / path
    return path.resolve()


def _optional_string(
    payload: Mapping[str, Any],
    key: str,
    section: str,
) -> str | None:
    value = payload.get(key)
    if value is None:
        return None
    if not isinstance(value, str):
        raise ConfigError(f"config.json {section}.{key} must be a string or null")
    text = value.strip()
    return text or None


def _require_http_url(value: str, label: str) -> str:
    """Return value unchanged when it is an absolute http(s) URL."""

    parsed = urlsplit(value)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ConfigError(
            f"{label} must be an absolute http:// or https:// URL"
        )
    return value


def load_config(path: Path) -> Config:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise ConfigError(f"config file not found: {path}") from exc
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ConfigError(f"cannot read config file {path}: {exc}") from exc

    if not isinstance(payload, dict):
        raise ConfigError("config.json must contain a JSON object")

    raw_keywords = payload.get("keywords")
    if not isinstance(raw_keywords, list) or not raw_keywords:
        raise ConfigError("config.json keywords must be a non-empty array")
    keywords = []
    for item in raw_keywords:
        if not isinstance(item, str) or not item.strip():
            raise ConfigError(
                "config.json keywords must contain non-empty strings"
            )
        keywords.append(item.strip())

    threshold = payload.get("default_threshold")
    if isinstance(threshold, bool) or not isinstance(threshold, (int, float)):
        raise ConfigError("config.json default_threshold must be a number")
    threshold = float(threshold)
    if not math.isfinite(threshold) or threshold < 0:
        raise ConfigError(
            "config.json default_threshold must be a finite non-negative number"
        )

    retention = payload.get("snapshot_retention")
    if isinstance(retention, bool) or not isinstance(retention, int):
        raise ConfigError("config.json snapshot_retention must be an integer")
    if retention < 1:
        raise ConfigError("config.json snapshot_retention must be at least 1")

    display_name = payload.get("display_name", DEFAULT_DISPLAY_NAME)
    if not isinstance(display_name, str) or not display_name.strip():
        raise ConfigError(
            "config.json display_name must be a non-empty string"
        )
    display_name = display_name.strip()
    if "\r" in display_name or "\n" in display_name:
        raise ConfigError("config.json display_name must be a single line")

    source = payload.get("source", {})
    if not isinstance(source, dict):
        raise ConfigError("config.json source must be an object")
    source_type = source.get("type", "paged_json")
    if not isinstance(source_type, str) or not source_type.strip():
        raise ConfigError(
            "config.json source.type must be a non-empty string"
        )
    source_base_url = source.get("base_url", "")
    if not isinstance(source_base_url, str):
        raise ConfigError("config.json source.base_url must be a string")
    source_base_url = source_base_url.strip()
    if source_base_url:
        _require_http_url(source_base_url, "config.json source.base_url")
    source_path: Path | None = None
    source_options: dict[str, Any] = {
        key: value
        for key, value in source.items()
        if key not in {"type", "base_url", "path"}
    }
    raw_source_path = source.get("path")
    if raw_source_path is not None:
        if not isinstance(raw_source_path, str) or not raw_source_path.strip():
            raise ConfigError(
                "config.json source.path must be a non-empty string"
            )
        source_path = _relative_path(raw_source_path, path)
        source_options["path"] = source_path

    notify = payload.get("notify", {})
    if not isinstance(notify, dict):
        raise ConfigError("config.json notify must be an object")
    notify_channel = notify.get("channel", "email")
    if not isinstance(notify_channel, str) or not notify_channel.strip():
        raise ConfigError(
            "config.json notify.channel must be a non-empty string"
        )
    email = notify.get("email", {})
    if not isinstance(email, dict):
        raise ConfigError("config.json notify.email must be an object")
    raw_credentials_path = email.get("credentials_path")
    credentials_path: Path | None = None
    if raw_credentials_path is not None:
        if (
            not isinstance(raw_credentials_path, str)
            or not raw_credentials_path.strip()
        ):
            raise ConfigError(
                "config.json notify.email.credentials_path must be a "
                "non-empty string or null"
            )
        credentials_path = _relative_path(raw_credentials_path, path)

    digest = payload.get("digest", {})
    if not isinstance(digest, dict):
        raise ConfigError("config.json digest must be an object")
    digest_enabled = digest.get("enabled", True)
    if not isinstance(digest_enabled, bool):
        raise ConfigError("config.json digest.enabled must be a boolean")
    digest_min_rate = digest.get("min_rate", 50)
    if (
        isinstance(digest_min_rate, bool)
        or not isinstance(digest_min_rate, (int, float))
    ):
        raise ConfigError("config.json digest.min_rate must be a number")
    digest_min_rate = float(digest_min_rate)
    if not math.isfinite(digest_min_rate) or digest_min_rate < 0:
        raise ConfigError(
            "config.json digest.min_rate must be a finite "
            "non-negative number"
        )
    digest_max_applicants = digest.get("max_applicants", 100)
    if (
        isinstance(digest_max_applicants, bool)
        or not isinstance(digest_max_applicants, (int, float))
    ):
        raise ConfigError(
            "config.json digest.max_applicants must be a number"
        )
    digest_max_applicants = float(digest_max_applicants)
    if not math.isfinite(digest_max_applicants) or digest_max_applicants < 0:
        raise ConfigError(
            "config.json digest.max_applicants must be a finite "
            "non-negative number"
        )

    scoring = payload.get("scoring", {})
    if not isinstance(scoring, dict):
        raise ConfigError("config.json scoring must be an object")
    scoring_type = scoring.get("type", "none")
    if not isinstance(scoring_type, str) or not scoring_type.strip():
        raise ConfigError(
            "config.json scoring.type must be a non-empty string"
        )
    profile_path: Path | None = None
    raw_profile_path = scoring.get("profile_path")
    if raw_profile_path is not None:
        if not isinstance(raw_profile_path, str) or not raw_profile_path.strip():
            raise ConfigError(
                "config.json scoring.profile_path must be a non-empty "
                "string or null"
            )
        profile_path = _relative_path(raw_profile_path, path)
    min_stars = scoring.get("min_stars", 7)
    if (
        isinstance(min_stars, bool)
        or not isinstance(min_stars, int)
        or min_stars < 0
        or min_stars > 10
    ):
        raise ConfigError(
            "config.json scoring.min_stars must be an integer between 0 and 10"
        )
    scoring_base_url = _optional_string(scoring, "base_url", "scoring")
    if scoring_base_url is not None:
        _require_http_url(scoring_base_url, "config.json scoring.base_url")
    scoring_model = _optional_string(scoring, "model", "scoring")
    timeout = scoring.get("timeout", 60.0)
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)):
        raise ConfigError("config.json scoring.timeout must be a number")
    timeout = float(timeout)
    if not math.isfinite(timeout) or timeout <= 0:
        raise ConfigError(
            "config.json scoring.timeout must be a finite positive number"
        )
    retries = scoring.get("retries", 1)
    if (
        isinstance(retries, bool)
        or not isinstance(retries, int)
        or retries < 0
    ):
        raise ConfigError(
            "config.json scoring.retries must be a non-negative integer"
        )
    output_dir: Path | None = None
    raw_out = payload.get("out")
    if raw_out is not None:
        if not isinstance(raw_out, str) or not raw_out.strip():
            raise ConfigError("config.json out must be a non-empty string")
        output_dir = _relative_path(raw_out, path)

    return Config(
        keywords=tuple(keywords),
        default_threshold=threshold,
        snapshot_retention=retention,
        display_name=display_name,
        source_type=source_type.strip(),
        source_base_url=source_base_url,
        source_path=source_path,
        source_options=source_options,
        notify_channel=notify_channel.strip(),
        notify_email=EmailConfig(credentials_path=credentials_path),
        digest=DigestConfig(
            enabled=digest_enabled,
            min_rate=digest_min_rate,
            max_applicants=digest_max_applicants,
        ),
        scoring=ScoringConfig(
            type=scoring_type.strip(),
            profile_path=profile_path,
            min_stars=min_stars,
            base_url=scoring_base_url,
            model=scoring_model,
            timeout=timeout,
            retries=retries,
        ),
        output_dir=output_dir,
    )


def resolve_base_url(
    args: argparse.Namespace,
    config: Config,
    *,
    env: Mapping[str, str] | None = None,
) -> str:
    """Resolve the listing endpoint: CLI, environment, then config file."""

    environment = os.environ if env is None else env
    for value in (
        getattr(args, "base_url", None),
        environment.get(BASE_URL_ENV),
        config.source_base_url,
    ):
        if isinstance(value, str) and value.strip():
            return _require_http_url(value.strip(), "source.base_url")
    raise ConfigError(
        "source.base_url 不能为空；请设置 source.base_url 或环境变量 "
        "JOBWATCH_BASE_URL 指向招募列表接口"
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="jobwatch",
        description=(
            "Collect job listings, score matches, and notify on new "
            "opportunities."
        ),
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=DEFAULT_CONFIG,
        help=f"config file (default: {DEFAULT_CONFIG})",
    )
    parser.add_argument(
        "--base-url",
        default=None,
        help=(
            "source listing endpoint (overrides the environment "
            "variable and config source.base_url)"
        ),
    )
    parser.add_argument(
        "--threshold",
        type=float,
        default=None,
        help="minimum hourly rate for recommendations (config default is used otherwise)",
    )
    parser.add_argument(
        "--dry-run",
        dest="dry_run",
        action="store_true",
        help=(
            "run the full pipeline but print the notification subject/body "
            "instead of delivering it"
        ),
    )
    parser.add_argument(
        "--fetch-only",
        action="store_true",
        help="fetch the full listing, compare nothing, and write nothing",
    )
    parser.add_argument(
        "--min-stars",
        type=int,
        default=None,
        metavar="N",
        help="minimum stars to include (config default: 7)",
    )
    parser.add_argument(
        "--no-score",
        action="store_true",
        help="skip scoring and notification; only refresh the report",
    )
    parser.add_argument(
        "--no-digest",
        action="store_true",
        help="skip the daily low-competition digest",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="continue when the new snapshot is below half of the previous one",
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=None,
        help=f"output directory (config out or default: {DEFAULT_OUT_DIR})",
    )
    parser.add_argument(
        "--report",
        type=Path,
        default=DEFAULT_REPORT_PATH,
        help=f"HTML report path (default: {DEFAULT_REPORT_PATH})",
    )
    parser.add_argument(
        "--source",
        default=None,
        metavar="NAME",
        help="override config source.type",
    )
    parser.add_argument(
        "--scorer",
        default=None,
        metavar="NAME",
        help="override config scoring.type",
    )
    parser.add_argument(
        "--notifier",
        default=None,
        metavar="NAME",
        help="override config notify.channel",
    )
    return parser


def _config_path_from_argv(argv: Sequence[str]) -> Path:
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    known, _ = parser.parse_known_args(list(argv))
    return known.config


def _one_line(value: Any) -> str:
    if value is None:
        return ""
    return (
        str(value)
        .replace("\r", " ")
        .replace("\n", " ")
        .replace("\t", " ")
        .strip()
    )


def _summary_entry(prefix: str, job: Job) -> str:
    return " ".join(
        [
            prefix,
            _one_line(job.raw.get("projectDisplayId")) or "—",
            _one_line(job.title) or "—",
            rate_text(job),
            f"申请{job.applicants if job.applicants is not None else '—'}",
            _one_line(job.raw.get("itemType")) or "—",
            ",".join(job.tags) or "—",
        ]
    )


def render_summary(
    change: ChangeSet,
    recommendations: Sequence[Job],
) -> str:
    lines = [
        "SUMMARY "
        f"added={len(change.added)} gone={len(change.gone)} "
        f"status={len(change.status_changed)} "
        f"matched={len(recommendations)} total={change.total}"
    ]
    for job in recommendations:
        lines.append(_summary_entry("MATCH", job))
    for job in change.added:
        lines.append(_summary_entry("NEW", job))
    for job in change.gone:
        lines.append(_summary_entry("GONE", job))
    return "\n".join(lines)


def _args_out(args: argparse.Namespace) -> Path:
    value = getattr(args, "out", None)
    return value if value is not None else DEFAULT_OUT_DIR


def _append_log(
    args: argparse.Namespace,
    run_at: datetime,
    **fields: Any,
) -> None:
    try:
        append_run_log(_args_out(args) / "run.log", run_at=run_at, **fields)
    except OSError as exc:
        print(
            f"warning: cannot write run log: {exc}",
            file=sys.stderr,
        )


def _skip_email(reason: str, *, dry_run: bool) -> None:
    if dry_run:
        print(f"EMAIL skipped: {reason}")
    else:
        print(f"EMAIL skipped: {reason}", file=sys.stderr)


def _print_dry_run_message(message: EmailMessage, kind: str) -> None:
    body = plain_body(message)
    print(f"Subject: {message['Subject']}")
    print()
    print(body, end="" if body.endswith("\n") else "\n")
    print()
    print(f"[dry-run] {kind} not sent")


def _print_dry_run_email(message: EmailMessage) -> None:
    _print_dry_run_message(message, "email")


def _print_dry_run_digest(message: EmailMessage) -> None:
    _print_dry_run_message(message, "digest")


class _CallableNotifier(Notifier):
    """Compatibility adapter for tests that inject a message callable."""

    name = "callable"

    def __init__(
        self,
        mailer: Callable[[EmailMessage], None],
        display_name: str = DEFAULT_DISPLAY_NAME,
    ) -> None:
        self._mailer = mailer
        self._display_name = display_name

    def send(
        self,
        items: Sequence[ScoredCandidate],
        run_at: datetime,
    ) -> None:
        self._mailer(
            build_email(
                items,
                run_at=run_at,
                display_name=self._display_name,
            )
        )

    def send_digest(
        self,
        items: Sequence[ScoredCandidate],
        run_at: datetime,
    ) -> None:
        self._mailer(
            build_digest_email(
                items,
                run_at=run_at,
                display_name=self._display_name,
            )
        )


def _read_state(path: Path) -> dict[str, Any]:
    try:
        if not path.exists():
            return {}
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(
            f"cannot read state {path}: {type(exc).__name__}"
        ) from None
    if not isinstance(payload, dict):
        raise ValueError(f"state {path} is not a JSON object")
    return payload


def _digest_is_due(
    args: argparse.Namespace,
    config: Config,
    digest_day: date,
) -> bool:
    if not config.digest.enabled or bool(
        getattr(args, "no_digest", False)
    ):
        return False
    try:
        state = _read_state(_args_out(args) / "state.json")
    except ValueError:
        return False
    return state.get(DIGEST_STATE_KEY) != digest_day.isoformat()


def _notifier_name(
    args: argparse.Namespace,
    config: Config,
) -> str:
    value = getattr(args, "notifier", None)
    if isinstance(value, str) and value.strip():
        return value.strip()
    return config.notify_channel


def _configured_notifier(
    args: argparse.Namespace,
    config: Config,
) -> Notifier:
    name = _notifier_name(args, config)
    kwargs: dict[str, Any] = {"display_name": config.display_name}
    if name.strip().casefold() == "email":
        kwargs["toml_path"] = config.notify_email.credentials_path
    return get_notifier(name, **kwargs)


def _maybe_send_digest(
    args: argparse.Namespace,
    config: Config,
    items: Sequence[ScoredCandidate],
    run_at: datetime,
    digest_day: date,
    *,
    dry_run: bool,
    notifier: Notifier | None = None,
) -> tuple[str, str, int]:
    """Return ``(status, error, exit_code)`` for the daily digest."""

    if not config.digest.enabled or bool(
        getattr(args, "no_digest", False)
    ):
        return "skip", "", 0

    state_path = _args_out(args) / "state.json"
    try:
        state = _read_state(state_path)
    except ValueError as exc:
        return "no", f"state: {exc}", 2

    day_text = digest_day.isoformat()
    if state.get(DIGEST_STATE_KEY) == day_text:
        return "skip", "", 0

    if not items:
        return "no", "", 0

    message = build_digest_email(
        items,
        run_at=run_at,
        display_name=config.display_name,
    )
    if dry_run:
        _print_dry_run_digest(message)
        return "no", "", 0

    if notifier is None:
        try:
            notifier = _configured_notifier(args, config)
        except ValueError as exc:
            return "no", f"notify: {exc}", 2

    try:
        notifier.send_digest(items, run_at)
    except MailError as exc:
        return "no", f"digest-mail: {exc}", 3
    except (NotImplementedError, AttributeError) as exc:
        return "no", f"digest-notify: {exc}", 2

    state[DIGEST_STATE_KEY] = day_text
    try:
        write_json(state_path, state)
    except OSError as exc:
        return "yes", f"state: {exc}", 2

    print(f"DIGEST sent: {message['Subject']}", file=sys.stderr)
    return "yes", "", 0


def _fetch_from_source(
    source: JobSource,
) -> tuple[list[Job], int, int]:
    jobs = source.fetch_all()
    result = getattr(source, "last_result", None)
    if isinstance(result, FetchResult):
        return jobs, result.total_elements, result.total_pages
    return jobs, len(jobs), 1 if jobs else 0


def _source_from_config(
    args: argparse.Namespace,
    config: Config,
) -> JobSource:
    name = (
        args.source
        if isinstance(getattr(args, "source", None), str)
        and args.source.strip()
        else config.source_type
    ).strip().casefold()
    if name == "paged_json":
        return get_source(
            name,
            base_url=resolve_base_url(args, config),
        )
    if name == "jsonfile":
        if config.source_path is None:
            raise ConfigError(
                "source.path 不能为空；jsonfile source 需要指向 JSON 文件"
            )
        return get_source(name, path=config.source_path)
    return get_source(name, **dict(config.source_options))


def _build_scorer(
    args: argparse.Namespace,
    config: Config,
) -> Scorer:
    name = (
        args.scorer
        if isinstance(getattr(args, "scorer", None), str)
        and args.scorer.strip()
        else config.scoring.type
    ).strip().casefold()
    if name == "none":
        return get_scorer(name)

    profile_text = load_profile(config.scoring.profile_path)
    if name == "openai":
        kwargs: dict[str, Any] = {
            "profile_text": profile_text,
            "retries": config.scoring.retries,
            "timeout": config.scoring.timeout,
        }
        if config.scoring.base_url is not None:
            kwargs["base_url"] = config.scoring.base_url
        if config.scoring.model is not None:
            kwargs["model"] = config.scoring.model
        return get_scorer(name, **kwargs)
    return get_scorer(name)


def run(
    args: argparse.Namespace,
    config: Config,
    *,
    fetcher: Callable[[], Sequence[Job]] | None = None,
    source: JobSource | None = None,
    now: datetime | None = None,
    agent: Callable[[str], str] | None = None,
    scorer: Scorer | None = None,
    mailer: Callable[[EmailMessage], None] | None = None,
    today: date | None = None,
    digest_notifier: Notifier | None = None,
) -> int:
    run_at = now or datetime.now(timezone.utc)
    threshold = (
        config.default_threshold
        if args.threshold is None
        else args.threshold
    )
    if threshold < 0 or not math.isfinite(threshold):
        print(
            "invalid data: --threshold must be a finite non-negative number",
            file=sys.stderr,
        )
        _append_log(
            args,
            run_at,
            total="-",
            added="-",
            candidates="-",
            scores=[],
            sent=False,
            error="invalid args: --threshold",
        )
        return 2

    min_stars = (
        config.scoring.min_stars
        if getattr(args, "min_stars", None) is None
        else args.min_stars
    )
    if (
        isinstance(min_stars, bool)
        or not isinstance(min_stars, int)
        or min_stars < 0
        or min_stars > 10
    ):
        print(
            "invalid data: --min-stars must be an integer between 0 and 10",
            file=sys.stderr,
        )
        _append_log(
            args,
            run_at,
            total="-",
            added="-",
            candidates="-",
            scores=[],
            sent=False,
            error="invalid args: --min-stars",
        )
        return 2

    dry_run = bool(getattr(args, "dry_run", False))
    no_score = bool(getattr(args, "no_score", False))
    digest_day = today if today is not None else run_at.astimezone().date()
    digest_target = digest_notifier
    if digest_target is None and mailer is not None:
        digest_target = _CallableNotifier(
            mailer,
            display_name=config.display_name,
        )

    active_source = source
    fetched: list[Job]
    try:
        if fetcher is not None:
            fetched = list(fetcher())
            if any(not isinstance(job, Job) for job in fetched):
                raise ValueError("fetcher must return Job objects")
        else:
            if active_source is None:
                active_source = _source_from_config(args, config)
            fetched, _, _ = _fetch_from_source(active_source)
    except FetchError as exc:
        _append_log(
            args,
            run_at,
            total="-",
            added="-",
            candidates="-",
            scores=[],
            sent=False,
            error=f"fetch: {exc}",
        )
        raise

    loader = (
        active_source.to_job
        if active_source is not None
        else job_from_mapping
    )
    try:
        previous = latest_snapshot(_args_out(args) / "snapshots", loader)
    except SnapshotError as exc:
        _append_log(
            args,
            run_at,
            total=len(fetched),
            added="-",
            candidates="-",
            scores=[],
            sent=False,
            error=f"snapshot: {exc}",
        )
        raise
    previous_jobs = list(previous.jobs) if previous else []
    sharp_drop = bool(
        previous
        and len(fetched) < len(previous_jobs) * SANITY_RATIO
    )

    if sharp_drop and not args.force:
        print(
            "sanity check failed: fetched "
            f"{len(fetched)} records, less than half of the previous "
            f"snapshot ({len(previous_jobs)} records); refusing to write "
            "any artifacts (rerun with --force to continue)",
            file=sys.stderr,
        )
        _append_log(
            args,
            run_at,
            total=len(fetched),
            added="-",
            candidates="-",
            scores=[],
            sent=False,
            error=(
                f"sanity: fetched {len(fetched)}, "
                f"previous {len(previous_jobs)}"
            ),
        )
        return 3
    if sharp_drop and args.force:
        print(
            "warning: snapshot count dropped sharply; --force is writing "
            "the result anyway",
            file=sys.stderr,
        )

    change = build_changes(previous_jobs, fetched, run_at)
    recommendations = select_recommendations(
        fetched,
        change,
        config.keywords,
        threshold,
    )

    try:
        report = render_report(
            run_at,
            change,
            recommendations,
            display_name=config.display_name,
        )
        if not dry_run:
            snapshot_path = write_snapshot(
                _args_out(args),
                fetched,
                run_at,
                config.snapshot_retention,
            )
            write_json(
                _args_out(args) / "changes" / f"{snapshot_path.stem}.json",
                change.as_dict(),
            )
            write_text(args.report, report)
    except OSError as exc:
        _append_log(
            args,
            run_at,
            total=len(fetched),
            added=len(change.added),
            candidates="-",
            scores=[],
            sent=False,
            error=f"write: {exc}",
        )
        raise

    print(render_summary(change, recommendations))

    notification_candidates = select_notification_candidates(
        fetched,
        change,
        config.keywords,
        threshold,
    )
    candidates = [item.job for item in notification_candidates]
    origins = {item.id: item.origin for item in notification_candidates}
    revived_count = sum(
        1 for item in notification_candidates if item.origin == "revived"
    )
    has_inputs = bool(change.added) or any(
        item.to_status == "RUNNING" for item in change.status_changed
    )
    digest_due = _digest_is_due(args, config, digest_day)
    digest_records = (
        select_digest_candidates(
            fetched,
            config.digest.min_rate,
            config.digest.max_applicants,
        )
        if digest_due
        else []
    )

    notification_ids = {job.id for job in candidates}
    digest_ids: set[str] = set()
    combined = list(candidates)
    seen_ids = set(notification_ids)
    for job in digest_records:
        digest_ids.add(job.id)
        if job.id in seen_ids:
            continue
        seen_ids.add(job.id)
        combined.append(job)
        origins[job.id] = "digest"

    if no_score:
        _append_log(
            args,
            run_at,
            total=len(fetched),
            added=len(change.added),
            candidates=len(candidates),
            scores=[],
            sent=False,
            revived=revived_count,
            digest="no",
        )
        return 0

    if not combined:
        digest_status, digest_error, digest_code = _maybe_send_digest(
            args,
            config,
            [],
            run_at,
            digest_day,
            dry_run=dry_run,
            notifier=digest_target,
        )
        _append_log(
            args,
            run_at,
            total=len(fetched),
            added=len(change.added),
            candidates=0,
            scores=[],
            sent=False,
            error=digest_error,
            revived=revived_count,
            digest=digest_status,
        )
        if digest_error:
            print(f"digest failed: {digest_error}", file=sys.stderr)
        reason = (
            "no prefiltered candidates"
            if has_inputs
            else "no added or revived records this run"
        )
        _skip_email(reason, dry_run=dry_run)
        return digest_code

    try:
        if agent is not None:
            active_scorer: Scorer = CallablePromptScorer(
                agent,
                profile_text=load_profile(config.scoring.profile_path),
                retries=config.scoring.retries,
            )
        elif scorer is not None:
            active_scorer = scorer
        else:
            active_scorer = _build_scorer(args, config)
        scores = active_scorer.score(combined)
        scored = materialize_scores(combined, scores, origins)
    except (ScoreError, ValueError) as exc:
        digest_status, digest_error, _ = _maybe_send_digest(
            args,
            config,
            [],
            run_at,
            digest_day,
            dry_run=dry_run,
            notifier=digest_target,
        )
        error = f"score: {exc}"
        if digest_error:
            error += f"; {digest_error}"
        _append_log(
            args,
            run_at,
            total=len(fetched),
            added=len(change.added),
            candidates=len(candidates),
            scores=[],
            sent=False,
            error=error,
            revived=revived_count,
            digest=digest_status,
        )
        if digest_error:
            print(f"digest failed: {digest_error}", file=sys.stderr)
        print(f"scoring failed: {exc}", file=sys.stderr)
        return 2

    high_stars = filter_high_stars(
        (item for item in scored if item.id in notification_ids),
        min_stars,
    )
    digest_stars = filter_high_stars(
        (item for item in scored if item.id in digest_ids),
        min_stars,
    )
    if not high_stars:
        digest_status, digest_error, digest_code = _maybe_send_digest(
            args,
            config,
            digest_stars,
            run_at,
            digest_day,
            dry_run=dry_run,
            notifier=digest_target,
        )
        _append_log(
            args,
            run_at,
            total=len(fetched),
            added=len(change.added),
            candidates=len(candidates),
            scores=scored,
            sent=False,
            error=digest_error,
            revived=revived_count,
            digest=digest_status,
        )
        if digest_error:
            print(f"digest failed: {digest_error}", file=sys.stderr)
        if candidates:
            _skip_email(
                f"no candidate reached --min-stars {min_stars}",
                dry_run=dry_run,
            )
        else:
            reason = (
                "no prefiltered candidates"
                if has_inputs
                else "no added or revived records this run"
            )
            _skip_email(reason, dry_run=dry_run)
        return digest_code

    message = build_email(
        high_stars,
        run_at=run_at,
        display_name=config.display_name,
    )
    if dry_run:
        _print_dry_run_email(message)
        digest_status, digest_error, digest_code = _maybe_send_digest(
            args,
            config,
            digest_stars,
            run_at,
            digest_day,
            dry_run=dry_run,
            notifier=digest_target,
        )
        _append_log(
            args,
            run_at,
            total=len(fetched),
            added=len(change.added),
            candidates=len(candidates),
            scores=scored,
            sent=False,
            error=digest_error,
            revived=revived_count,
            digest=digest_status,
        )
        if digest_error:
            print(f"digest failed: {digest_error}", file=sys.stderr)
        return digest_code

    if mailer is not None:
        notifier: Notifier = _CallableNotifier(
            mailer,
            display_name=config.display_name,
        )
    else:
        try:
            notifier = _configured_notifier(args, config)
        except ValueError as exc:
            digest_status, digest_error, _ = _maybe_send_digest(
                args,
                config,
                digest_stars,
                run_at,
                digest_day,
                dry_run=dry_run,
                notifier=digest_target,
            )
            error = f"notify: {exc}"
            if digest_error:
                error += f"; {digest_error}"
            _append_log(
                args,
                run_at,
                total=len(fetched),
                added=len(change.added),
                candidates=len(candidates),
                scores=scored,
                sent=False,
                error=error,
                revived=revived_count,
                digest=digest_status,
            )
            if digest_error:
                print(f"digest failed: {digest_error}", file=sys.stderr)
            print(f"error: {exc}", file=sys.stderr)
            return 2

    try:
        notifier.send(high_stars, run_at)
    except MailError as exc:
        digest_status, digest_error, _ = _maybe_send_digest(
            args,
            config,
            digest_stars,
            run_at,
            digest_day,
            dry_run=dry_run,
            notifier=digest_target
            if digest_target is not None
            else notifier,
        )
        error = f"mail: {exc}"
        if digest_error:
            error += f"; {digest_error}"
        _append_log(
            args,
            run_at,
            total=len(fetched),
            added=len(change.added),
            candidates=len(candidates),
            scores=scored,
            sent=False,
            error=error,
            revived=revived_count,
            digest=digest_status,
        )
        if digest_error:
            print(f"digest failed: {digest_error}", file=sys.stderr)
        print(f"email failed: {exc}", file=sys.stderr)
        return 3

    print(f"EMAIL sent: {message['Subject']}", file=sys.stderr)
    digest_status, digest_error, digest_code = _maybe_send_digest(
        args,
        config,
        digest_stars,
        run_at,
        digest_day,
        dry_run=dry_run,
        notifier=digest_target if digest_target is not None else notifier,
    )
    _append_log(
        args,
        run_at,
        total=len(fetched),
        added=len(change.added),
        candidates=len(candidates),
        scores=scored,
        sent=True,
        error=digest_error,
        revived=revived_count,
        digest=digest_status,
    )
    if digest_error:
        print(f"digest failed: {digest_error}", file=sys.stderr)
    return digest_code


def main(argv: list[str] | None = None) -> int:
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    config_path = _config_path_from_argv(raw_argv)
    config: Config | None = None
    config_error: ConfigError | None = None
    try:
        config = load_config(config_path)
    except ConfigError as exc:
        config_error = exc

    args = build_parser().parse_args(raw_argv)

    if config_error is not None:
        _append_log(
            args,
            datetime.now(timezone.utc),
            total="-",
            added="-",
            candidates="-",
            scores=[],
            sent=False,
            error=f"config: {config_error}",
        )
        print(f"error: {config_error}", file=sys.stderr)
        return 2

    assert config is not None
    args.out = args.out or config.output_dir or DEFAULT_OUT_DIR

    try:
        source = _source_from_config(args, config)
    except (ConfigError, ValueError) as exc:
        _append_log(
            args,
            datetime.now(timezone.utc),
            total="-",
            added="-",
            candidates="-",
            scores=[],
            sent=False,
            error=f"config: {exc}",
        )
        print(f"error: {exc}", file=sys.stderr)
        return 2

    if args.fetch_only:
        try:
            jobs, total_elements, total_pages = _fetch_from_source(source)
        except FetchError as exc:
            print(f"fetch failed: {exc}", file=sys.stderr)
            return 2
        print(f"fetched={len(jobs)}")
        print(f"total_elements={total_elements}")
        print(f"pages={total_pages}")
        return 0

    try:
        return run(args, config, source=source)
    except (
        ConfigError,
        FetchError,
        SnapshotError,
        ScoreError,
        MailError,
        ValueError,
        OSError,
    ) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
if __name__ == "__main__":
    raise SystemExit(main())
