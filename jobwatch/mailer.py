"""Build and send the HTML notification email."""

from __future__ import annotations

import email.policy
import html
import os
import smtplib
import ssl
import time
import tomllib
from dataclasses import dataclass, field
from datetime import datetime, timezone
from email.message import EmailMessage
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from .model import DEFAULT_DISPLAY_NAME, list_text, rate_text
from .scoring import ScoredCandidate


SMTP_HOST = "smtp.gmail.com"
SMTP_PORT = 465
SMTP_TIMEOUT = 30.0
SMTP_POLICY = email.policy.SMTP.clone(cte_type="7bit")
ORIGIN_LABELS = {
    "new": "新增",
    "revived": "恢复开放",
}


class MailError(RuntimeError):
    """Raised when credentials or SMTP delivery fail."""


@dataclass(frozen=True)
class Credentials:
    user: str = field(repr=False)
    password: str = field(repr=False)

    def __repr__(self) -> str:
        return "Credentials(<redacted>)"


def _env_credentials(
    env: Mapping[str, str],
) -> Credentials | None:
    user = (env.get("JOBWATCH_SMTP_USER") or "").strip()
    password = (env.get("JOBWATCH_SMTP_PASS") or "").strip()
    if not user and not password:
        return None
    if not user or not password:
        raise MailError(
            "JOBWATCH_SMTP_USER and JOBWATCH_SMTP_PASS must both be set"
        )
    return Credentials(user=user, password=password)


def load_credentials(
    env: Mapping[str, str] | None = None,
    toml_path: Path | None = None,
) -> Credentials:
    """Read env vars first, then ``[imap]`` credentials from ``toml_path``."""

    from_env = _env_credentials(os.environ if env is None else env)
    if from_env is not None:
        return from_env

    if toml_path is None:
        raise MailError(
            "SMTP credentials are not configured: set "
            "JOBWATCH_SMTP_USER/JOBWATCH_SMTP_PASS, or set "
            "notify.email.credentials_path in config.json to a TOML "
            "file with an [imap] section"
        )

    try:
        raw = toml_path.read_bytes()
    except FileNotFoundError:
        raise MailError(
            "SMTP credentials are not configured: set "
            "JOBWATCH_SMTP_USER/JOBWATCH_SMTP_PASS, or set "
            "notify.email.credentials_path in config.json; "
            f"cannot find {toml_path}"
        ) from None
    except OSError as exc:
        raise MailError(
            f"cannot read SMTP credential file {toml_path}: "
            f"{type(exc).__name__}"
        ) from None
    try:
        payload = tomllib.loads(raw.decode("utf-8-sig"))
    except (UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        raise MailError(
            f"cannot parse SMTP credential file {toml_path}: "
            f"{type(exc).__name__}"
        ) from None

    section = payload.get("imap")
    if not isinstance(section, dict):
        raise MailError(
            f"SMTP credential file {toml_path} has no [imap] section"
        )
    user = section.get("user")
    password = section.get("password")
    if (
        not isinstance(user, str)
        or not user.strip()
        or not isinstance(password, str)
        or not password.strip()
    ):
        raise MailError(
            f"SMTP credential file {toml_path} needs [imap] user and password"
        )
    return Credentials(user=user.strip(), password=password.strip())


def _clean(value: Any) -> str:
    if value is None:
        return ""
    return (
        str(value)
        .replace("\r", " ")
        .replace("\n", " ")
        .replace("\t", " ")
        .strip()
    )


def _run_at_text(run_at: datetime) -> str:
    if run_at.tzinfo is None:
        run_at = run_at.replace(tzinfo=timezone.utc)
    return run_at.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def _origin_text(item: ScoredCandidate) -> str:
    return ORIGIN_LABELS.get(item.origin, ORIGIN_LABELS["new"])


def _item_text(index: int, item: ScoredCandidate) -> str:
    job = item.job
    lines = [
        f"{index}. {_clean(job.title) or '未命名招募'}",
        f"   来源：{_origin_text(item)}",
        f"   项目号：{_clean(job.raw.get('projectDisplayId')) or '—'}",
        f"   时薪区间：{rate_text(job)}",
        "   当前申请人数："
        f"{_clean(job.applicants) or '—'}",
        f"   星级：{item.stars}/10",
        f"   打分理由：{_clean(item.reason) or '—'}",
        f"   设备：{list_text(job.devices, '、')}",
        f"   领域：{list_text(job.tags, '、')}",
    ]
    return "\n".join(lines)


def _item_html(index: int, item: ScoredCandidate) -> str:
    job = item.job
    rows = [
        ("来源", _origin_text(item)),
        ("项目号", _clean(job.raw.get("projectDisplayId")) or "—"),
        ("时薪区间", rate_text(job)),
        (
            "当前申请人数",
            _clean(job.applicants) or "—",
        ),
        ("星级", f"{item.stars}/10"),
        ("打分理由", _clean(item.reason) or "—"),
        ("设备", list_text(job.devices, "、")),
        ("领域", list_text(job.tags, "、")),
    ]
    row_html = "".join(
        "<tr>"
        f'<th style="text-align:left;padding:6px 12px 6px 0;'
        f'color:#64748b;font-weight:600;white-space:nowrap;">'
        f"{html.escape(label)}</th>"
        f'<td style="padding:6px 0;color:#0f172a;">'
        f"{html.escape(value)}</td>"
        "</tr>"
        for label, value in rows
    )
    name = html.escape(_clean(job.title) or "未命名招募")
    return (
        '<div style="border:1px solid #e2e8f0;border-radius:10px;'
        'padding:16px 18px;margin:0 0 14px;">'
        f'<div style="font-size:16px;font-weight:700;color:#0f172a;'
        f'margin:0 0 10px;">{index}. {name}</div>'
        f'<table role="presentation" style="border-collapse:collapse;'
        f'font-size:14px;line-height:1.5;">{row_html}</table>'
        "</div>"
    )


def build_email(
    items: Sequence[ScoredCandidate],
    *,
    run_at: datetime | None = None,
    account: str | None = None,
    display_name: str = DEFAULT_DISPLAY_NAME,
) -> EmailMessage:
    if not items:
        raise ValueError("cannot build an email without items")
    if run_at is None:
        run_at = datetime.now(timezone.utc)

    subject = f"{display_name} 高星招募 {len(items)} 条"
    generated = _run_at_text(run_at)
    text_lines = [subject, f"生成时间：{generated}", ""]
    for index, item in enumerate(items, 1):
        text_lines.append(_item_text(index, item))
        text_lines.append("")
    text_body = "\n".join(text_lines).rstrip() + "\n"

    cards = "".join(
        _item_html(index, item)
        for index, item in enumerate(items, 1)
    )
    html_body = (
        "<!doctype html>\n"
        '<html lang="zh-CN"><head><meta charset="utf-8">'
        f"<title>{html.escape(subject)}</title></head>"
        '<body style="margin:0;padding:24px;background:#f8fafc;'
        'font-family:\'Segoe UI\',\'Microsoft YaHei\',sans-serif;">'
        '<div style="max-width:720px;margin:0 auto;">'
        '<h1 style="font-size:22px;color:#0f172a;margin:0 0 6px;">'
        f"{html.escape(subject)}</h1>"
        '<p style="color:#64748b;font-size:13px;margin:0 0 18px;">'
        f"生成时间：{html.escape(generated)}</p>"
        f"{cards}"
        '<p style="color:#94a3b8;font-size:12px;margin:18px 0 0;">'
        "由 jobwatch 自动生成</p>"
        "</div></body></html>"
    )

    message = EmailMessage()
    message["Subject"] = subject
    if account:
        message["From"] = account
        message["To"] = account
    message.set_content(text_body)
    message.add_alternative(html_body, subtype="html")
    return message


def _digest_key(item: ScoredCandidate) -> tuple[Any, ...]:
    job = item.job
    return (
        job.applicants is None,
        job.applicants if job.applicants is not None else 0,
        -(job.rate_max if job.rate_max is not None else 0.0),
        _clean(job.title).casefold(),
        _clean(job.id),
    )


def _digest_item_text(index: int, item: ScoredCandidate) -> str:
    job = item.job
    name = _clean(job.title) or "未命名招募"
    return "\n".join(
        [
            f"{index}. 名称：{name}",
            f"   项目号：{_clean(job.raw.get('projectDisplayId')) or '—'}",
            f"   时薪区间：{rate_text(job)}",
            "   申请人数："
            f"{_clean(job.applicants) or '—'}",
            f"   星级：{item.stars}/10",
            f"   打分理由：{_clean(item.reason) or '—'}",
            f"   设备：{list_text(job.devices, '、')}",
            f"   领域：{list_text(job.tags, '、')}",
        ]
    )


def _digest_item_html(index: int, item: ScoredCandidate) -> str:
    job = item.job
    name = _clean(job.title) or "未命名招募"
    rows = [
        ("名称", name),
        ("项目号", _clean(job.raw.get("projectDisplayId")) or "—"),
        ("时薪区间", rate_text(job)),
        (
            "申请人数",
            _clean(job.applicants) or "—",
        ),
        ("星级", f"{item.stars}/10"),
        ("打分理由", _clean(item.reason) or "—"),
        ("设备", list_text(job.devices, "、")),
        ("领域", list_text(job.tags, "、")),
    ]
    row_html = "".join(
        "<tr>"
        f'<th style="text-align:left;padding:6px 12px 6px 0;'
        f'color:#64748b;font-weight:600;white-space:nowrap;">'
        f"{html.escape(label)}</th>"
        f'<td style="padding:6px 0;color:#0f172a;">'
        f"{html.escape(value)}</td>"
        "</tr>"
        for label, value in rows
    )
    name_html = html.escape(name)
    return (
        '<div style="border:1px solid #e2e8f0;border-radius:10px;'
        'padding:16px 18px;margin:0 0 14px;">'
        f'<div style="font-size:16px;font-weight:700;color:#0f172a;'
        f'margin:0 0 10px;">{index}. {name_html}</div>'
        f'<table role="presentation" style="border-collapse:collapse;'
        f'font-size:14px;line-height:1.5;">{row_html}</table>'
        "</div>"
    )


def build_digest_email(
    items: Sequence[ScoredCandidate],
    *,
    run_at: datetime | None = None,
    account: str | None = None,
    display_name: str = DEFAULT_DISPLAY_NAME,
) -> EmailMessage:
    """Build the daily low-competition digest email."""

    if not items:
        raise ValueError("cannot build a digest email without items")
    if run_at is None:
        run_at = datetime.now(timezone.utc)

    ordered = sorted(items, key=_digest_key)
    subject = f"{display_name} 低竞争机会 {len(ordered)} 条（日报）"
    generated = _run_at_text(run_at)
    text_lines = [subject, f"生成时间：{generated}", ""]
    for index, item in enumerate(ordered, 1):
        text_lines.append(_digest_item_text(index, item))
        text_lines.append("")
    text_body = "\n".join(text_lines).rstrip() + "\n"

    cards = "".join(
        _digest_item_html(index, item)
        for index, item in enumerate(ordered, 1)
    )
    html_body = (
        "<!doctype html>\n"
        '<html lang="zh-CN"><head><meta charset="utf-8">'
        f"<title>{html.escape(subject)}</title></head>"
        '<body style="margin:0;padding:24px;background:#f8fafc;'
        'font-family:\'Segoe UI\',\'Microsoft YaHei\',sans-serif;">'
        '<div style="max-width:720px;margin:0 auto;">'
        '<h1 style="font-size:22px;color:#0f172a;margin:0 0 6px;">'
        f"{html.escape(subject)}</h1>"
        '<p style="color:#64748b;font-size:13px;margin:0 0 18px;">'
        f"生成时间：{html.escape(generated)}</p>"
        f"{cards}"
        '<p style="color:#94a3b8;font-size:12px;margin:18px 0 0;">'
        "由 jobwatch 自动生成</p>"
        "</div></body></html>"
    )

    message = EmailMessage()
    message["Subject"] = subject
    if account:
        message["From"] = account
        message["To"] = account
    message.set_content(text_body)
    message.add_alternative(html_body, subtype="html")
    return message


def plain_body(message: EmailMessage) -> str:
    part = message.get_body(preferencelist=("plain",))
    if part is None:
        return ""
    return part.get_content()


class GmailMailer:
    """SMTP_SSL sender with one retry for connect/login, never for send."""

    def __init__(
        self,
        credentials: Credentials,
        *,
        smtp_factory: Callable[..., Any] = smtplib.SMTP_SSL,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._credentials = credentials
        self._smtp_factory = smtp_factory
        self._sleep = sleep
        self._ssl_context = ssl.create_default_context()

    def _set_same_account(self, message: EmailMessage) -> None:
        user = self._credentials.user
        for header in ("From", "To"):
            if header in message:
                message.replace_header(header, user)
            else:
                message[header] = user

    def send(self, message: EmailMessage) -> None:
        self._set_same_account(message)
        credentials = self._credentials
        client = None
        for attempt in range(2):
            try:
                client = self._smtp_factory(
                    SMTP_HOST,
                    SMTP_PORT,
                    timeout=SMTP_TIMEOUT,
                    context=self._ssl_context,
                )
                client.login(credentials.user, credentials.password)
                break
            except (smtplib.SMTPException, OSError, TimeoutError):
                if client is not None:
                    try:
                        client.close()
                    except Exception:
                        pass
                client = None
                if attempt == 0:
                    self._sleep(2.0)
                    continue
                raise MailError(
                    "SMTP connection/login failed after 2 attempts"
                ) from None

        if client is None:
            raise MailError("SMTP connection/login failed")

        try:
            payload = message.as_bytes(policy=SMTP_POLICY)
        except Exception as exc:
            try:
                client.quit()
            except Exception:
                pass
            raise MailError(
                f"cannot serialize email: {type(exc).__name__}"
            ) from None

        try:
            refused = client.sendmail(
                credentials.user,
                [credentials.user],
                payload,
            )
        except (smtplib.SMTPException, OSError, TimeoutError):
            raise MailError("SMTP send failed") from None
        finally:
            try:
                client.quit()
            except Exception:
                pass

        if refused:
            raise MailError("SMTP server refused the recipient")


__all__ = [
    "Credentials",
    "GmailMailer",
    "MailError",
    "SMTP_HOST",
    "SMTP_POLICY",
    "SMTP_PORT",
    "SMTP_TIMEOUT",
    "build_digest_email",
    "build_email",
    "load_credentials",
    "plain_body",
]
