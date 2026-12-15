from __future__ import annotations

import copy
import json
import unittest
from pathlib import Path
from urllib.error import URLError

from jobwatch import api
from jobwatch.api import FetchError, fetch_all


FIXTURES = Path(__file__).resolve().parent / "fixtures"
BASE_URL = "https://listing.test/api/search"


def load_fixture(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


class FakeResponse:
    def __init__(self, payload: dict):
        self._raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")

    def read(self) -> bytes:
        return self._raw

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        return False


def make_opener(pages: dict[int, dict], calls: list[int]):
    def opener(request, timeout):
        if timeout != 30:
            raise AssertionError(f"unexpected timeout: {timeout}")
        if request.full_url != BASE_URL:
            raise AssertionError(f"unexpected URL: {request.full_url}")
        body = json.loads(request.data.decode("utf-8"))
        if "pageNum" in body:
            raise AssertionError("ignored pageNum must not be sent")
        page_index = body["pageIndex"]
        page_num = page_index + 1
        calls.append(page_index)
        return FakeResponse(pages[page_num])

    return opener


class ApiTests(unittest.TestCase):
    def test_pagination_combines_pages_and_matches_total(self):
        page1 = copy.deepcopy(load_fixture("page1.json"))
        page2 = load_fixture("page2.json")
        page1["data"]["totalElements"] = 102
        page1["data"]["totalPages"] = 2

        self.assertEqual(len(page1["data"]["results"]), 100)
        self.assertEqual(len(page2["data"]["results"]), 2)
        calls: list[int] = []
        result = fetch_all(
            base_url=BASE_URL,
            opener=make_opener({1: page1, 2: page2}, calls),
            sleep=lambda seconds: None,
        )

        self.assertEqual(calls, [0, 1])
        self.assertEqual(result.total_elements, 102)
        self.assertEqual(result.total_pages, 2)
        self.assertEqual(len(result.records), result.total_elements)
        self.assertEqual(result.records[:100], page1["data"]["results"])
        self.assertEqual(result.records[-2:], page2["data"]["results"])

    def test_saved_page1_has_the_expected_response_shape(self):
        page1 = load_fixture("page1.json")
        self.assertEqual(page1["status"], 200)
        self.assertEqual(page1["data"]["totalElements"], 224)
        self.assertEqual(page1["data"]["totalPages"], 3)
        self.assertEqual(len(page1["data"]["results"]), 100)
        self.assertIn("recruitmentId", page1["data"]["results"][0])

    def test_saved_fixtures_are_fully_synthetic(self):
        for name in ("page1.json", "page2.json"):
            text = (FIXTURES / name).read_text(encoding="utf-8")
            for forbidden in (
                "applicationCandidates",
                "avatar",
                "http://",
                "https://",
            ):
                self.assertNotIn(forbidden, text, f"{name}: {forbidden}")
            payload = json.loads(text)
            for record in payload["data"]["results"]:
                self.assertRegex(
                    record["recruitmentId"],
                    r"^test-\d{4}$",
                )

    def test_duplicate_recruitment_id_across_pages_is_rejected(self):
        page1 = copy.deepcopy(load_fixture("page1.json"))
        page2 = copy.deepcopy(load_fixture("page2.json"))
        page1["data"]["totalElements"] = 102
        page1["data"]["totalPages"] = 2
        page2["data"]["results"][0]["recruitmentId"] = (
            page1["data"]["results"][0]["recruitmentId"]
        )
        calls: list[int] = []

        with self.assertRaises(FetchError) as caught:
            fetch_all(
                base_url=BASE_URL,
                opener=make_opener({1: page1, 2: page2}, calls),
                sleep=lambda seconds: None,
            )

        self.assertIn(
            "duplicate recruitmentId across pages",
            str(caught.exception),
        )

    def test_record_without_recruitment_id_is_rejected(self):
        page1 = copy.deepcopy(load_fixture("page1.json"))
        page1["data"]["totalElements"] = 100
        page1["data"]["totalPages"] = 1
        page1["data"]["results"][0]["recruitmentId"] = "   "
        calls: list[int] = []

        with self.assertRaises(FetchError) as caught:
            fetch_all(
                base_url=BASE_URL,
                opener=make_opener({1: page1}, calls),
                sleep=lambda seconds: None,
            )

        self.assertIn(
            "has no usable recruitmentId",
            str(caught.exception),
        )

    def test_failed_page_retries_twice_then_fails_the_run(self):
        page1 = copy.deepcopy(load_fixture("page1.json"))
        page1["data"]["totalElements"] = 102
        page1["data"]["totalPages"] = 2
        calls: list[int] = []
        delays: list[float] = []

        def opener(request, timeout):
            body = json.loads(request.data.decode("utf-8"))
            page_index = body["pageIndex"]
            page_num = page_index + 1
            calls.append(page_index)
            if page_num == 2:
                raise URLError("simulated offline")
            return FakeResponse(page1)

        with self.assertRaises(FetchError) as caught:
            fetch_all(
                base_url=BASE_URL,
                opener=opener,
                sleep=delays.append,
            )

        self.assertEqual(calls, [0, 1, 1, 1])
        self.assertEqual(delays, [1, 2])
        self.assertIn("page 2 failed after 3 attempts", str(caught.exception))

    def test_declared_total_mismatch_is_rejected(self):
        page1 = copy.deepcopy(load_fixture("page1.json"))
        page2 = copy.deepcopy(load_fixture("page2.json"))
        page1["data"]["totalElements"] = 103
        page1["data"]["totalPages"] = 2
        page2["data"]["totalElements"] = 103
        calls: list[int] = []

        with self.assertRaises(FetchError) as caught:
            fetch_all(
                base_url=BASE_URL,
                opener=make_opener({1: page1, 2: page2}, calls),
                sleep=lambda seconds: None,
            )

        self.assertIn("refusing a partial snapshot", str(caught.exception))

    def test_pagination_metadata_change_is_rejected(self):
        page1 = copy.deepcopy(load_fixture("page1.json"))
        page2 = copy.deepcopy(load_fixture("page2.json"))
        page1["data"]["totalElements"] = 102
        page1["data"]["totalPages"] = 2
        page2["data"]["totalPages"] = 3
        calls: list[int] = []

        with self.assertRaises(FetchError) as caught:
            fetch_all(
                base_url=BASE_URL,
                opener=make_opener({1: page1, 2: page2}, calls),
                sleep=lambda seconds: None,
            )

        self.assertIn("pagination metadata changed", str(caught.exception))


class UrlValidationTests(unittest.TestCase):
    INVALID_URLS = (
        "",
        "   ",
        "file:///etc/passwd",
        "ftp://example.com/api",
        "javascript:alert(1)",
        "https://",
        "http:///path",
        "/api/list",
        "api/list",
    )

    def test_fetch_all_rejects_invalid_base_urls(self):
        for value in self.INVALID_URLS:
            with self.subTest(value=value):
                with self.assertRaises(FetchError):
                    fetch_all(
                        base_url=value,
                        opener=lambda request, timeout: None,
                        sleep=lambda seconds: None,
                    )

    def test_read_page_rejects_invalid_base_urls(self):
        for value in self.INVALID_URLS:
            with self.subTest(value=value):
                with self.assertRaises(FetchError):
                    api._read_page(
                        1,
                        base_url=value,
                        page_size=10,
                        timeout=1.0,
                        opener=lambda request, timeout: None,
                    )


if __name__ == "__main__":
    unittest.main()
