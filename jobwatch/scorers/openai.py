"""OpenAI-compatible chat-completions scorer using only ``urllib``."""

from __future__ import annotations

import json
import os
from typing import Any, Callable, Mapping
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

from ..prompt import DEFAULT_PROFILE
from ..scoring import PromptScorer, ScoreError


class OpenAIScorer(PromptScorer):
    """POST one prompt to an OpenAI-compatible ``/chat/completions`` API."""

    name = "openai"

    def __init__(
        self,
        base_url: str = "https://api.openai.com/v1",
        model: str = "gpt-4o-mini",
        api_key: str | None = None,
        timeout: float = 60.0,
        opener: Callable[..., Any] | None = None,
        profile_text: str = DEFAULT_PROFILE,
        *,
        retries: int = 1,
    ) -> None:
        super().__init__(profile_text, retries=retries)
        if not isinstance(base_url, str) or not base_url.strip():
            raise ValueError("base_url must be a non-empty string")
        parsed = urlsplit(base_url.strip())
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            raise ValueError(
                "base_url must be an absolute http:// or https:// URL"
            )
        if not isinstance(model, str) or not model.strip():
            raise ValueError("model must be a non-empty string")
        if timeout <= 0:
            raise ValueError("timeout must be positive")
        self.base_url = base_url.strip().rstrip("/")
        self.model = model.strip()
        self.api_key = (
            api_key
            if api_key is not None
            else os.environ.get("OPENAI_API_KEY", "")
        )
        self.timeout = float(timeout)
        self._opener = opener or urlopen

    def _request_body(self, prompt: str) -> bytes:
        return json.dumps(
            {
                "model": self.model,
                "messages": [{"role": "user", "content": prompt}],
                "temperature": 0,
            },
            ensure_ascii=False,
        ).encode("utf-8")

    def complete(self, prompt: str) -> str:
        headers = {
            "Accept": "application/json",
            "Content-Type": "application/json",
        }
        if self.api_key.strip():
            headers["Authorization"] = f"Bearer {self.api_key.strip()}"
        request = Request(
            f"{self.base_url}/chat/completions",
            data=self._request_body(prompt),
            headers=headers,
            method="POST",
        )
        try:
            with self._opener(request, timeout=self.timeout) as response:
                raw = response.read()
        except HTTPError as exc:
            try:
                detail = exc.read(500).decode("utf-8", errors="replace")
            except Exception:
                detail = ""
            suffix = f": {detail}" if detail else ""
            raise ScoreError(
                f"OpenAI endpoint returned HTTP {exc.code}{suffix}"
            ) from None
        except (URLError, TimeoutError, OSError) as exc:
            raise ScoreError(
                f"OpenAI endpoint request failed: {exc}"
            ) from None

        try:
            payload: Mapping[str, Any] = json.loads(
                raw.decode("utf-8-sig")
            )
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ScoreError(
                f"OpenAI endpoint returned invalid JSON: {type(exc).__name__}"
            ) from None
        choices = payload.get("choices")
        if not isinstance(choices, list) or not choices:
            raise ScoreError("OpenAI endpoint returned no choices")
        first = choices[0]
        if not isinstance(first, dict):
            raise ScoreError("OpenAI endpoint returned a malformed choice")
        message = first.get("message")
        if not isinstance(message, dict):
            raise ScoreError("OpenAI endpoint returned no message")
        content = message.get("content")
        if not isinstance(content, str):
            raise ScoreError("OpenAI endpoint returned no text content")
        return content


__all__ = ["OpenAIScorer"]
