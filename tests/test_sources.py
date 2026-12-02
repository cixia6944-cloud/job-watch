from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from jobwatch.api import FetchError
from jobwatch.sources import (
    SOURCES,
    eliteai_to_job,
    get_source,
    job_from_mapping,
)


class MappingTests(unittest.TestCase):
    def test_eliteai_mapping_uses_normalized_fields(self):
        raw = {
            "recruitmentId": "r1",
            "recruitmentName": "数据项目",
            "recruitmentStatus": "RUNNING",
            "hourlyRateMin": "20",
            "hourlyRateMax": 30,
            "applicationCount": 4,
            "workDevices": "PC",
            "domains": "数据,评测",
            "projectDisplayId": "A1",
        }

        job = eliteai_to_job(raw)

        self.assertEqual(job.id, "r1")
        self.assertEqual(job.title, "数据项目")
        self.assertEqual(job.status, "RUNNING")
        self.assertEqual(job.rate_min, 20)
        self.assertEqual(job.rate_max, 30)
        self.assertEqual(job.applicants, 4)
        self.assertEqual(job.devices, ("PC",))
        self.assertEqual(job.tags, ("数据", "评测"))
        self.assertEqual(job.raw, raw)

    def test_missing_optional_fields_fill_none_or_empty(self):
        job = eliteai_to_job({"recruitmentId": "r1"})

        self.assertEqual(job.title, "")
        self.assertIsNone(job.rate_min)
        self.assertIsNone(job.rate_max)
        self.assertIsNone(job.applicants)
        self.assertEqual(job.devices, ())
        self.assertEqual(job.tags, ())

    def test_json_mapping_uses_normalized_names_and_keeps_raw(self):
        raw = {
            "id": "j1",
            "title": "Agent 项目",
            "status": "RUNNING",
            "rate_min": 10,
            "rate_max": 20,
            "applicants": 2,
            "devices": ["PC"],
            "tags": ["Agent"],
            "url": "https://example.com/jobs/j1",
        }

        job = job_from_mapping(raw)

        self.assertEqual(job.id, "j1")
        self.assertEqual(job.tags, ("Agent",))
        self.assertEqual(job.url, "https://example.com/jobs/j1")
        self.assertEqual(job.raw, raw)


class JsonFileSourceTests(unittest.TestCase):
    def test_supports_array_and_items_object(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            array_path = root / "array.json"
            array_path.write_text(
                json.dumps([{"id": "a", "title": "A"}]),
                encoding="utf-8",
            )
            items_path = root / "items.json"
            items_path.write_text(
                json.dumps({"items": [{"id": "b", "title": "B"}]}),
                encoding="utf-8",
            )

            array_jobs = get_source("jsonfile", path=array_path).fetch_all()
            item_jobs = get_source("jsonfile", path=items_path).fetch_all()

        self.assertEqual([job.id for job in array_jobs], ["a"])
        self.assertEqual([job.id for job in item_jobs], ["b"])

    def test_invalid_shape_and_duplicate_ids_fail_clearly(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            bad_path = root / "bad.json"
            bad_path.write_text('{"nope": []}', encoding="utf-8")
            duplicate_path = root / "duplicate.json"
            duplicate_path.write_text(
                json.dumps([{"id": "a", "title": "A"}] * 2),
                encoding="utf-8",
            )

            with self.assertRaises(FetchError):
                get_source("jsonfile", path=bad_path).fetch_all()
            with self.assertRaises(FetchError):
                get_source("jsonfile", path=duplicate_path).fetch_all()

    def test_registry_contains_both_implementations(self):
        self.assertIn("eliteai", SOURCES)
        self.assertIn("jsonfile", SOURCES)


if __name__ == "__main__":
    unittest.main()
