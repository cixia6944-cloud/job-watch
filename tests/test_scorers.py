from __future__ import annotations

import json
import os
import unittest
from unittest.mock import patch

from jobwatch.scorers import SCORERS, get_scorer
from jobwatch.scorers.none import NoneScorer
from jobwatch.scorers.openai import OpenAIScorer
from tests.support import job


class FakeResponse:
    def __init__(self, payload: dict):
        self.raw = json.dumps(payload).encode("utf-8")

    def read(self):
        return self.raw

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        return False


class NoneScorerTests(unittest.TestCase):
    def test_formula_is_deterministic_and_competition_first(self):
        quiet = job("quiet", applications=0, rate_max=30)
        busy = job("busy", applications=900, rate_max=99)
        scores = NoneScorer().score([busy, quiet])

        self.assertEqual(scores["quiet"].stars, 10)
        self.assertEqual(scores["busy"].stars, 0)
        self.assertEqual(
            NoneScorer().score([busy, quiet]),
            scores,
        )

    def test_single_candidate_gets_ten_stars(self):
        scores = NoneScorer().score([job("only")])
        self.assertEqual(scores["only"].stars, 10)


class OpenAIScorerTests(unittest.TestCase):
    def test_posts_openai_body_and_parses_content(self):
        seen = {}
        reply = [{"id": "a", "stars": 8, "reason": "匹配"}]

        def opener(request, timeout):
            seen["url"] = request.full_url
            seen["timeout"] = timeout
            seen["headers"] = dict(request.headers)
            seen["body"] = json.loads(request.data.decode("utf-8"))
            return FakeResponse(
                {"choices": [{"message": {"content": json.dumps(reply)}}]}
            )

        scorer = OpenAIScorer(
            base_url="https://example.com/v1",
            model="test-model",
            api_key="secret",
            opener=opener,
            timeout=12,
        )
        scores = scorer.score([job("a")])

        self.assertEqual(scores["a"].stars, 8)
        self.assertEqual(
            seen["url"],
            "https://example.com/v1/chat/completions",
        )
        self.assertEqual(seen["timeout"], 12.0)
        self.assertEqual(seen["body"]["model"], "test-model")
        self.assertEqual(seen["body"]["temperature"], 0)
        self.assertEqual(
            seen["headers"]["Authorization"],
            "Bearer secret",
        )

    def test_api_key_defaults_to_environment(self):
        with patch.dict(os.environ, {"OPENAI_API_KEY": "env-key"}):
            scorer = OpenAIScorer(base_url="https://example.com/v1")
        self.assertEqual(scorer.api_key, "env-key")

    def test_rejects_invalid_base_urls(self):
        with patch.dict(os.environ, {"OPENAI_API_KEY": "env-key"}):
            for value in (
                "",
                "   ",
                "file:///etc/passwd",
                "ftp://example.com/v1",
                "javascript:alert(1)",
                "https://",
                "http:///path",
                "/v1",
                "v1/chat",
            ):
                with self.subTest(value=value):
                    with self.assertRaises(ValueError):
                        OpenAIScorer(base_url=value)


class RegistryTests(unittest.TestCase):
    def test_registry_has_none_and_openai(self):
        self.assertEqual(
            set(SCORERS),
            {"none", "openai"},
        )
        self.assertIsInstance(get_scorer("none"), NoneScorer)

    def test_unknown_scorer_lists_available_names(self):
        with self.assertRaises(ValueError) as caught:
            get_scorer("missing")
        message = str(caught.exception)
        self.assertIn("unknown scorer", message)
        self.assertIn("openai", message)


if __name__ == "__main__":
    unittest.main()
