"""Alma CLI scorer with lazy command discovery and a persistent thread."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any, Callable, Sequence

from ..prompt import DEFAULT_PROFILE
from ..scoring import PromptScorer, ScoreError
from ..storage import write_json


SCORER_TITLE = "eliteai-scorer"
STATE_KEY = "scorer_thread_id"
_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
_QUOTED_RE = re.compile(r'"([^"]+)"')
_TOKEN_RE = re.compile(r"[A-Za-z0-9_-]{10,}")


def strip_ansi(value: str) -> str:
    return _ANSI_RE.sub("", value)


def _clean_detail(value: str, limit: int = 300) -> str:
    text = " ".join(strip_ansi(value).split())
    if len(text) > limit:
        text = text[: limit - 1] + "…"
    return text


def resolve_alma_command() -> list[str]:
    """Return an argv prefix that can be launched without a shell.

    Discovery is deliberately lazy: importing this module on a machine without
    Alma must not fail.
    """

    found = shutil.which("alma")
    if not found:
        raise ScoreError("alma CLI was not found on PATH")
    path = Path(found)
    if path.suffix.lower() not in (".cmd", ".bat"):
        return [str(path)]

    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        text = ""
    quoted = _QUOTED_RE.findall(text)
    if len(quoted) >= 2:
        executable, script = quoted[0], quoted[1]
        if Path(executable).suffix.lower() == ".exe":
            return [executable, script]

    comspec = os.environ.get("COMSPEC") or "cmd.exe"
    return [comspec, "/d", "/s", "/c", str(path)]


def parse_thread_id(stdout: str) -> str:
    text = strip_ansi(stdout).strip()
    match = re.search(r'"id"\s*:\s*"([^"]+)"', text)
    if match:
        return match.group(1)
    tokens = [
        token
        for token in _TOKEN_RE.findall(text)
        if token.casefold() != SCORER_TITLE
    ]
    if not tokens:
        raise ScoreError("alma thread spawn did not print a thread id")
    return tokens[-1]


def extract_reply(stdout: str) -> str:
    """Remove the ``=== title [id] — done`` header from thread wait output."""

    text = strip_ansi(stdout)
    lines = text.splitlines()
    if lines and lines[0].lstrip().startswith("==="):
        header = lines[0].strip()
        lowered = header.casefold()
        if "timeout" in lowered or "failed" in lowered:
            raise ScoreError(
                f"alma thread wait did not finish: {_clean_detail(header)}"
            )
        return "\n".join(lines[1:]).strip()
    return text.strip()


def _read_state(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ScoreError(
            f"cannot read scoring state {path}: {type(exc).__name__}"
        ) from None
    if not isinstance(payload, dict):
        raise ScoreError(f"scoring state {path} is not a JSON object")
    return payload


def _stored_thread_id(path: Path) -> str | None:
    payload = _read_state(path)
    value = payload.get(STATE_KEY)
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise ScoreError(
            f"scoring state {path} has an invalid {STATE_KEY}"
        )
    return value.strip()


def _store_thread_id(path: Path, thread_id: str) -> None:
    payload = _read_state(path)
    payload[STATE_KEY] = thread_id
    try:
        write_json(path, payload)
    except OSError as exc:
        raise ScoreError(
            f"cannot write scoring state {path}: {type(exc).__name__}"
        ) from None


def _timeout_seconds(value: str) -> float:
    match = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*([smh]?)\s*", value)
    if not match:
        raise ScoreError(f"invalid thread wait timeout: {value!r}")
    number = float(match.group(1))
    unit = match.group(2) or "s"
    return number * {"s": 1, "m": 60, "h": 3600}[unit]


class AlmaThreadAgent:
    """Send one prompt to a persistent scorer thread and return its reply."""

    def __init__(
        self,
        state_path: Path,
        *,
        title: str = SCORER_TITLE,
        wait_timeout: str = "10m",
        runner: Callable[..., Any] = subprocess.run,
        command: Sequence[str] | None = None,
    ) -> None:
        self.state_path = Path(state_path)
        self.title = title
        self.wait_timeout = wait_timeout
        self._wait_process_timeout = _timeout_seconds(wait_timeout) + 60.0
        self._runner = runner
        self._command = list(command) if command else None

    def _argv(self) -> list[str]:
        if self._command is None:
            self._command = resolve_alma_command()
        return list(self._command)

    def _run(self, args: list[str], *, timeout: float) -> str:
        try:
            proc = self._runner(
                [*self._argv(), *args],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
                check=False,
            )
        except subprocess.TimeoutExpired:
            raise ScoreError(
                f"alma {args[0]} {args[1]} timed out after {timeout:g}s"
            ) from None
        except OSError as exc:
            raise ScoreError(
                f"cannot run alma: {type(exc).__name__}"
            ) from None

        if proc.returncode != 0:
            detail = _clean_detail(
                (proc.stderr or "") + "\n" + (proc.stdout or "")
            )
            message = (
                f"alma {args[0]} {args[1]} failed with exit "
                f"{proc.returncode}"
            )
            if detail:
                message += f": {detail}"
            raise ScoreError(message)
        return proc.stdout or ""

    def __call__(self, prompt: str) -> str:
        if not isinstance(prompt, str) or not prompt.strip():
            raise ScoreError("scoring prompt is empty")

        thread_id = _stored_thread_id(self.state_path)
        if thread_id:
            self._run(
                ["thread", "send", thread_id, prompt],
                timeout=180.0,
            )
        else:
            spawned = self._run(
                ["thread", "spawn", self.title, prompt],
                timeout=180.0,
            )
            thread_id = parse_thread_id(spawned)
            _store_thread_id(self.state_path, thread_id)

        waited = self._run(
            [
                "thread",
                "wait",
                thread_id,
                "--timeout",
                self.wait_timeout,
            ],
            timeout=self._wait_process_timeout,
        )
        return extract_reply(waited)


class AlmaScorer(PromptScorer):
    """Adapt the existing persistent Alma thread to the ``Scorer`` contract."""

    name = "alma"

    def __init__(
        self,
        state_path: str | Path,
        *,
        profile_text: str = DEFAULT_PROFILE,
        retries: int = 1,
        title: str = SCORER_TITLE,
        wait_timeout: str = "10m",
        runner: Callable[..., Any] | None = None,
        command: Sequence[str] | None = None,
    ) -> None:
        super().__init__(profile_text, retries=retries)
        kwargs: dict[str, Any] = {
            "title": title,
            "wait_timeout": wait_timeout,
        }
        if runner is not None:
            kwargs["runner"] = runner
        if command is not None:
            kwargs["command"] = command
        self._agent = AlmaThreadAgent(Path(state_path), **kwargs)

    def complete(self, prompt: str) -> str:
        return self._agent(prompt)


__all__ = [
    "AlmaScorer",
    "AlmaThreadAgent",
    "SCORER_TITLE",
    "STATE_KEY",
    "extract_reply",
    "parse_thread_id",
    "resolve_alma_command",
    "strip_ansi",
]
