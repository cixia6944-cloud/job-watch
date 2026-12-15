"""Notification abstractions and the built-in email notifier."""

from __future__ import annotations

import abc
import smtplib
import sys
import time
from datetime import datetime
from email.message import EmailMessage
from pathlib import Path
from typing import Any, Callable, Sequence, TextIO

from .mailer import (
    Credentials,
    GmailMailer,
    build_digest_email,
    build_email,
    load_credentials,
    plain_body,
)
from .model import DEFAULT_DISPLAY_NAME
from .scoring import ScoredCandidate


class Notifier(abc.ABC):
    """Deliver a set of scored candidates for one monitor run."""

    name: str

    @abc.abstractmethod
    def send(
        self,
        items: Sequence[ScoredCandidate],
        run_at: datetime,
    ) -> None:
        """Deliver the items, raising on failure rather than silently skipping."""

    def send_digest(
        self,
        items: Sequence[ScoredCandidate],
        run_at: datetime,
    ) -> None:
        """Deliver the daily low-competition digest."""

        raise NotImplementedError(
            f"{type(self).__name__} does not support digest delivery"
        )


class EmailNotifier(Notifier):
    """Build and deliver the existing HTML/text email through GmailMailer."""

    name = "email"

    def __init__(
        self,
        credentials: Credentials | None = None,
        *,
        toml_path: Path | None = None,
        display_name: str = DEFAULT_DISPLAY_NAME,
        credentials_loader: Callable[[], Credentials] | None = None,
        smtp_factory: Callable[..., Any] = smtplib.SMTP_SSL,
        sleep: Callable[[float], None] = time.sleep,
        message_builder: Callable[..., EmailMessage] | None = None,
        digest_message_builder: Callable[..., EmailMessage] | None = None,
    ) -> None:
        self._credentials = credentials
        self._credentials_loader = credentials_loader or (
            lambda: load_credentials(toml_path=toml_path)
        )
        self._smtp_factory = smtp_factory
        self._sleep = sleep
        self._display_name = display_name
        self._message_builder = message_builder or build_email
        self._digest_message_builder = (
            digest_message_builder or build_digest_email
        )

    def _deliver(self, message: EmailMessage) -> None:
        credentials = (
            self._credentials
            if self._credentials is not None
            else self._credentials_loader()
        )
        GmailMailer(
            credentials,
            smtp_factory=self._smtp_factory,
            sleep=self._sleep,
        ).send(message)

    def send(
        self,
        items: Sequence[ScoredCandidate],
        run_at: datetime,
    ) -> None:
        message = self._message_builder(
            items,
            run_at=run_at,
            display_name=self._display_name,
        )
        self._deliver(message)

    def send_digest(
        self,
        items: Sequence[ScoredCandidate],
        run_at: datetime,
    ) -> None:
        message = self._digest_message_builder(
            items,
            run_at=run_at,
            display_name=self._display_name,
        )
        self._deliver(message)


class StdoutNotifier(Notifier):
    """Print the same plain-text email that would otherwise be sent."""

    name = "stdout"

    def __init__(
        self,
        stream: TextIO | None = None,
        *,
        display_name: str = DEFAULT_DISPLAY_NAME,
    ) -> None:
        self._stream = stream if stream is not None else sys.stdout
        self._display_name = display_name

    def _print(self, message: EmailMessage) -> None:
        body = plain_body(message)
        print(f"Subject: {message['Subject']}", file=self._stream)
        print(file=self._stream)
        print(body, end="" if body.endswith("\n") else "\n", file=self._stream)

    def send(
        self,
        items: Sequence[ScoredCandidate],
        run_at: datetime,
    ) -> None:
        self._print(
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
        self._print(
            build_digest_email(
                items,
                run_at=run_at,
                display_name=self._display_name,
            )
        )


NOTIFIERS: dict[str, type[Notifier]] = {
    EmailNotifier.name: EmailNotifier,
    StdoutNotifier.name: StdoutNotifier,
}


def get_notifier(name: str, **kwargs: Any) -> Notifier:
    """Instantiate a registered notifier, failing clearly for unknown names."""

    lookup = name.strip().casefold() if isinstance(name, str) else ""
    notifier_type = NOTIFIERS.get(lookup)
    if notifier_type is None:
        available = ", ".join(sorted(NOTIFIERS)) or "none"
        raise ValueError(
            f"unknown notifier {name!r}; available notifiers: {available}"
        )
    return notifier_type(**kwargs)


__all__ = [
    "EmailNotifier",
    "NOTIFIERS",
    "Notifier",
    "StdoutNotifier",
    "get_notifier",
]
